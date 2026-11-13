# 用 ODM/OpenSfM 做“逐张相对定向、实时贴到 Cesium 球面”的实现方案与 Codex 执行 Prompt

结论：能实现，但**不要每张图跑一遍 ODM 流程**。应写一个常驻 Python 进程，在 ODM 自带的 Python 环境里直接 import OpenSfM。每来一张图依次做：单图入库 → 提特征 → 与 3–5 张精选参考帧匹配 → 两视图相对定向 → 5–6 张图的小窗口增量重建（含 GPS/姿态先验对齐），从中取出新图矫正后的位姿；再用现有 `im_to_ground` 在局部东北天坐标里求四角，服务器端单应变换成“北朝上”的透明小图，由改造后的 `viewer.html` 每秒轮询、增量加图层。

## TL;DR

- **怎么实现**：ODM 只负责提供可运行的 OpenSfM。匹配用 `matching.match_images_with_pairs`，相对定向用 `reconstruction.two_view_reconstruction_general`。矫正位姿首选“小窗口 `incremental_reconstruction` + `orientation_prior` 对齐”，失败时走五级回退：sfm_window → relative_chain → rotation_only → prior_bias → prior。最大的几何坑是**相邻帧基线太短**：B/H ≲ 0.15 时 OpenSfM 认为像对不可重建，必须按 GPS 挑基线足够的参考帧。
- **核实中发现的冲突**：你读的是 ODM master（pixi 构建、OpenSfM 1187711），而最新正式发布的 3.6.2（2026-08-12，提交 47f41f1）很可能仍是 pixi 迁移之前的构建。依据有两条：NodeODM 的 PR 写明 pixi 切换要等到 3.6.2 发布之后；Docker Hub 上 `opendronemap/odm:3.6.2` 的 ENTRYPOINT 仍是 `python3 /code/run.py`。因此 Prompt 改成“先探测本机、以本机源码为准”。如果需要与 master 一致，可以用 `opendronemap/odm:edge`。
- **前端必须改**：按 CesiumJS 1.104 的 CHANGES.md，`SingleTileImageryProvider` 构造函数的 `options.tileHeight` 和 `options.tileWidth` 已改为必填，不传就要改用 `SingleTileImageryProvider.fromUrl`。Cesium 社区帖子《SingleTileImageryProvider loading many images》里，有用户报告 “loading more than 200 images crashes the client”，而且每张图都不到 300 kB。Cesium 开发者 Kevin Ring 也指出，WebGL 只保证片元着色器有 8 个纹理单元，每个图层可能占 2–3 个纹理。所以实时模式改为服务器端出降采样小图，并把图层数上限默认设为 60。下面的 Prompt 可以整段复制给 Codex。

------

## 一、结论与实现思路

### 1.1 结论

1. **“利用 ODM 的匹配和相对定向代码”，在工程上就是直接调用 ODM 打包的 OpenSfM Python API。** ODM 的 `stages/run_opensfm.py` 只是依次调用 OpenSfM 的 `detect_features / match_features / create_tracks / reconstruct` 命令。这些命令都是批处理，每次遍历全部影像，不能每秒调用一次。所以要在常驻进程里复用同一个 `DataSet`，逐张调用底层函数。
2. **相对定向本身没有绝对位置和尺度**，“矫正的位置与姿态”要由“相对定向 + GPS/云台姿态先验 + 小窗口平差对齐”共同得到。OpenSfM 的 `incremental_reconstruction` 起算时就是相对定向（`bootstrap_reconstruction → two_view_reconstruction_general`），之后做后方交会、带 GPS 的平差和 `align_reconstruction`，因此它是首选的矫正手段。另外再单独跑一次显式两视图相对定向：既满足“每张图做一次相对定向”的要求，也用于诊断和回退。
3. **贴图要从“按 yaw 旋转 + 外接矩形拉伸”改为“四角单应变换到经纬度栅格”。** 原做法只在近似正射时正确；而且全分辨率 canvas→PNG dataURL 每秒一张，会拖垮浏览器。
4. **两段式发布保证实时性**：图一到就按先验位姿出图（`status=prior, rev=0`），SfM 完成后替换成矫正版（`rev=1`）。积压时跳过 SfM。
5. 需要你确认的是：监视目录、ODM 环境获取方式、地面高程来源、样例影像位置（见第三节）。

### 1.2 端到端数据流

```
无人机/拷贝程序 ──每秒写入──► 监视目录 (默认 D:\opendronemap\incoming\*.JPG)
   │ watcher.py（0.5 s 轮询）：大小+mtime 连续 2 次不变 → 可打开 → 尾部有 JPEG EOI → imdecode 成功
   │ 过滤 *_V.JPG、去重/覆盖检测、拷贝到纯 ASCII 工作目录
   ▼ queue.Queue
 【唯一的 OpenSfM 工作线程】osfm_session.py
 ①入库   image_list.txt 追加 → DataSet/load_image_list → exif.extract_exif_from_file → save_exif
         → exif.camera_from_exif_metadata → save_camera_models → init_reference   〔照 actions/extract_metadata.py 单图逻辑〕
 ②先验   C0 = TopocentricConverter.to_topocentric(...) ; R0 = geometry.rotation_from_opk(...)
         ──► 立即发布先验图 (status=prior, rev=0)
 ③特征   features_processing.run_features_processing(data,[img],False)
 ④选帧   上一帧 + B/H∈[0.2,0.5] 的帧 + 邻航带最近帧，K≤5        〔自写 pose.py〕
 ⑤匹配   matching.match_images_with_pairs → matching.save_matches
 ⑥相对定向 reconstruction.two_view_reconstruction_general / two_view_reconstruction_rotation_only
 ⑦窗口重建 tracking.create_tracks_manager(5–6 张) → reconstruction.incremental_reconstruction → shot.pose
 ⑧门限+回退 sfm_window → relative_chain → rotation_only → prior_bias → prior
 ⑨足迹   ypr_from_R_wc → im_to_ground(ENU)×4 角 → reference.to_lla               〔复用 img2kml.im_to_ground〕
 ⑩出图   cv2.getPerspectiveTransform + warpPerspective → 北朝上 RGBA PNG；写 KML、manifest(rev=1)
   ▼
 server.py（ThreadingHTTPServer, 127.0.0.1:8080, 根目录 D:\opendronemap\cesium）
   静态文件 /output/... ；GET /api/overlays?since=<seq>
   ▼
 viewer.html?live=1：每 1 s 轮询 → SingleTileImageryProvider({url,rectangle,tileWidth,tileHeight})
   addImageryProvider / remove(layer,true) / 超上限删最旧 / 首张 flyTo
```

设计取舍：

- **用小窗口，不做全局增量**：全局 `grow_reconstruction` 的耗时随图数增长；窗口固定在 5–6 张，耗时近似恒定。代价是相邻图之间可能有亚米级不一致。
- **窗口对齐固定用 `orientation_prior`**：短窗口基本是一条直线航迹，`naive` 三维相似变换绕航线方向的倾斜不可观。
- **姿态换算一律经过 `R_wc`**：大疆/OpenSfM 的 roll 绕光轴，`im_to_ground` 的 roll 绕图像上方向轴，两者不同。所以只能先用 `ypr_from_R_wc` 换算，再喂给 `im_to_ground`。

------

## 二、给 Codex 的 Prompt

~~~markdown
# 任务：基于 ODM/OpenSfM 的“逐张相对定向 + 实时贴图到 Cesium”程序

## 0. 目标与完成定义
- 目标：常驻程序监视一个文件夹（约每秒新增 1 张无人机 JPG）。每来一张：OpenSfM 提特征 → 与精选参考帧匹配 → 两视图相对定向 → 小窗口重建得到矫正位姿 → 计算地面足迹 → 生成北朝上、带透明通道的贴图 → 网页 Cesium 三维球增量显示。
- 输入：`--watch <目录>`、`--odm-root <ODM 根目录>`、可选 `--ground-alt <米>`。
- 输出：`D:\opendronemap\cesium\output\live\<session>\` 下的 `overlays\*.png`、`kml\*.kml`、`manifest.json`；页面 `http://127.0.0.1:8080/output/viewer.html?live=1`。
- 完成定义：用 `tools\replay.py` 以 1 张/秒回放 ≥30 张样例时，须满足：
  - 每张图在 manifest 都有记录（状态、矫正前后位姿、耗时）；
  - 图到达后 ≤2 s 显示先验图，SfM 成功后替换为矫正图；
  - 单元测试全部通过；
  - 旧的静态 KML 模式和 `python img2kml.py <dir>` 行为不变。
- 非目标：不做稠密重建、网格、正射成果；不修改 ODM/OpenSfM 源码；不对每张图跑完整 ODM 流程（`run.py` 或 `opensfm` 命令行）。

## 1. 第一步：清点本机现状（结果写入 `D:\opendronemap\cesium\docs\ENV_REPORT.md`）
1. 列出 `D:\opendronemap\` 两层目录，确认 `cesium\output\` 下 4 个文件存在。若还不是 git 仓库，先 `git init` 并提交“原始快照”；之后每个阶段单独提交。
2. 找 ODM：依次检查 `--odm-root`、环境变量 `ODM_ROOT`、`C:\ODM`、`D:\opendronemap\odm_win`、`D:\opendronemap\ODM`。对每个候选记录：`VERSION` 内容；是否有 `run.bat`/`win32env.bat`；环境目录（`.pixi\envs\*`、`venv\` 等）；`SuperBuild\install\bin\opensfm\opensfm\`；`opendm\context.py`。
3. 找样例影像：在 `D:\opendronemap` 下搜 `*_V.JPG` 和 `data\longpath`（config.js 的 basePath 是 `/data/longpath/`）。找不到就停下来问用户。
4. 用 ODM 环境的 Python，对第一张样例打印 `opensfm.exif.extract_exif_from_file` 的结果（gps、opk、relative_altitude、width/height、camera），确认有大疆云台 XMP。
5. **以本机实际安装的 OpenSfM 源码为最终依据**。开工前读本机 `SuperBuild\install\bin\opensfm\opensfm\` 下的 `matching.py、reconstruction.py、tracking.py、features_processing.py、exif.py、geo.py、geometry.py、align.py、dataset.py、config.py、actions\extract_metadata.py`，逐一核对第 4 节的签名。不一致时以本机为准，并把差异写进 `docs\API_NOTES.md`。
6. 在 `D:\opendronemap\cesium\AGENTS.md` 写一份 ≤60 行的持久规则（第 3 节约束、测试命令、启动命令）。

## 2. 环境与路径
- Windows 10/11 x64，工作目录 `D:\opendronemap\`。按下表依次尝试获得 ODM 运行环境，前一条成功就停：

| 路线 | 做法 | 验证（成功才算可用） |
|---|---|---|
| A 已有安装 | 用第 1 步找到的根目录 | 激活环境（照本机 `run.bat` 的写法，master 版为 `call <ODM>\win32env.bat`）后执行 `python -c "import sys; sys.path.insert(0, r'<ODM>'); import opendm.context; from opensfm import pymap, pygeometry, pysfm, matching, reconstruction; print('ok')"` |
| B 安装包 | 从 https://github.com/OpenDroneMap/ODM/releases 下载最新 `ODM_Setup_<版本>.exe`（写作时为 3.6.2；3.6.0 没有安装包）。命令：`ODM_Setup_3.6.2.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER /DIR="D:\opendronemap\odm_win"` | 同 A，并检查 `<DIR>\VERSION` |
| C Docker | `docker pull opendronemap/odm:3.6.2`（与 master 一致的是 `:edge`）。3.6.2 的 ENTRYPOINT 是 `python3 /code/run.py`，跑自己的脚本须 `--entrypoint`：`docker run --rm -it --entrypoint bash -v D:/opendronemap:/work -p 8080:8080 opendronemap/odm:3.6.2` | 容器内 `cd /code && python3 -c "import opendm.context; from opensfm import pymap; print('ok')"` |
| D 源码构建 | 仅在 A–C 都不可行且用户同意时：`pixi install --locked` → `pixi run build` → `pixi run test`（需 VS2022 Build Tools） | `pixi run python -c "..."` |

- 安装包要点（master 的 `innosetup.iss`）：
  - `PrivilegesRequired=lowest`、`PrivilegesRequiredOverridesAllowed=commandline`，所以 `/CURRENTUSER` 有效；
  - `DefaultDirName=C:\ODM`、`UsePreviousAppDir=no`，升级时要重新传 `/DIR=`；
  - VC++ 运行库版本低于 `v14.14.26429.03` 时会以 `/quiet` 安装，非管理员下可能弹 UAC，失败就请用户先装 VC++ x64 运行库；
  - 安装路径用纯 ASCII、不含空格。
- **版本冲突（必须处理）**：第 4 节的 API 来自 ODM master（pixi 构建，OpenSfM `118771173cdf2ece8869f8b4e363d56a3d0b0c5c`）。3.6.2 安装包和 `:3.6.2` 镜像可能早于 pixi 迁移，环境目录名、`win32env.bat` 内容、OpenSfM 版本都可能不同。`odm_env.py` 不得写死 `.pixi\envs\gpu-prod`，要按探测结果激活环境。
- Linux/Docker：OpenSfM 要求预加载 tcmalloc。照本机 `<ODM>/SuperBuild/install/bin/opensfm/bin/opensfm` 脚本里的 `LD_PRELOAD` 写法，在启动 Python 之前设置（写进 `run_live.sh`）。Windows 不需要。
- OpenSfM 工作目录：`D:\opendronemap\cesium\work\<session>\opensfm\`（纯 ASCII）。

## 3. 硬性约束
1. 不修改 ODM 源码或安装目录；不往 ODM 环境 `pip install`。ODM 环境有 numpy、opencv、pyproj、pillow、lxml、scipy；没有 pykml、pyexif、astropy、pytest。
2. 新代码只用 ODM 环境已有的包和标准库，测试用 `unittest`。
3. 所有 OpenSfM 调用都在同一个工作线程里，全程复用同一个 `DataSet` 实例（`feature_loader` 的 lru_cache 以 data 对象为键）。
4. 不调用 `opensfm` 命令行、`extract_metadata.run_dataset`（遍历全部影像）、`extend_reconstruction`（按 track id 关联，不适合流式）。
5. 不使用旧 API：`reconstruction.resect(...)`、旧 `match_images` 返回值、`planar`、`configure.sh`、`winrun.bat`。
6. 不改变 `img2kml.py` 的 CLI 行为和 KML 现有字段；保留 viewer.html 的静态 KML 模式。
7. Windows 读写图像用 `cv2.imdecode(np.fromfile(p, np.uint8), flag)` 和 `cv2.imencode(ext, img)[1].tofile(p)`（`cv2.imread/imwrite` 不支持非 ASCII 路径）。
8. HTTP 只绑定 `127.0.0.1`（`http.server` 不适合生产）。
9. ODM 是 AGPL-3.0。如要对外提供服务或分发，先提示用户评估许可证。

## 4. 既有代码事实与 API 速查（以本机为准）
### 4.1 既有文件
- `img2kml.py`：
  - `im_to_ground(xp, yp, pitch, roll, yaw, x_cam, y_cam, h_cam, fp)`：图像中心为原点，x 右、y 上，角度用度。
  - `overlay_single(file)`：用 pyexif（依赖 exiftool）读 EXIF；`alt = GPSAltitude - 30`，地面高程写死；投影写死 `EPSG:4498`（114°–120°E，轴序 X 北 Y 东）。
  - KML：`gx:LatLonQuad`，顺序为左下、右下、右上、左上；`ExtendedData` 含 `rotation_deg`、`image_size`。
  - 顶层 import 了 lxml/pykml/pyexif/PIL/pyproj/astropy，其中 `etree/KML/GX/Schema/atan` 没有用到；`denom<=0` 和 `h_cam<=0` 都没有防护。
- `viewer.html`：Cesium 1.117 CDN；`Promise.all` 一次性加载 KML；全分辨率 canvas 旋转后 `toDataURL('image/png')`；`new SingleTileImageryProvider({url, rectangle})` 没传宽高。
- `config.js`：`window.OVERLAY_CONFIG = {basePath, kmlFiles}`。
- `README.md`：在 `cesium` 目录运行 `python -m http.server 8080`，打开 `/output/viewer.html`。

### 4.2 ODM 侧
- `opendm/context.py`：import 后会把 `<ODM>/SuperBuild/install/bin/opensfm` 加入 `sys.path`；Windows 上还用 `os.add_dll_directory` 注册 DLL 目录（master 版依赖 `CONDA_PREFIX`）。import 之前要先把 `<ODM>` 放进 `sys.path`。
- 不要用 `opendm/photo.py::ODM_Photo` 的姿态，它取的是 `FlightYawDegree`（机身航向）。姿态先验走 OpenSfM 的 `exif.extract_exif_from_file`，它取 `Gimbal*Degree`，并在站心坐标系里算 OPK。

### 4.3 OpenSfM API（提交 1187711）
```text
features_processing.run_features_processing(data, images: List[str], force: bool) -> None
matching.match_images_with_pairs(data, config_override, exifs, pairs, poses=None) -> Dict[(im1,im2), ndarray(N,2)]
    # 列0=im1特征下标, 列1=im2；< robust_matching_min_match(20) 为空；需 camera_models.json 已存在
matching.save_matches(data, images_ref, matched_pairs); data.find_matches(im1, im2); matching.clear_cache()
reconstruction.two_view_reconstruction_general(p1, p2, camera1, camera2, threshold, iterations,
    check_reversal=False, reversal_ratio=1.0) -> (R_rotvec|None, t|None, inliers, report)  # report["method"]: "5_point"|"plane_based"
    # p = data.load_features(im).points[idx, :2]（归一化坐标）；x_cam2 = Rodrigues(R)·x_cam1 + t，t 尺度不定
reconstruction.two_view_reconstruction_rotation_only(p1, p2, camera1, camera2, threshold) -> (R_rotvec, inliers)
tracking.load_features(data, images) -> (features, colors, segmentations, instances, depths)
tracking.load_matches(data, images)  # 迭代 ((im1,im2), matches)
tracking.create_tracks_manager(features, colors, segmentations, instances, matches, min_length, depths, ...)
reconstruction.incremental_reconstruction(data, tracks_manager) -> (report, List[Reconstruction])
reconstruction.reconstruct_from_prior(data, tracks_manager, rec_prior); reconstruction.grow_reconstruction(...)  # 可选模式
exif.extract_exif_from_file(fileobj, image_size_loader, use_exif_size, default_projection_type, name=None) -> dict
    # gps{latitude,longitude,altitude,dop,[*_std]}, relative_altitude, opk{omega,phi,kappa}(度), width, height, camera
    # 坑：有经纬度没有高度时 extract_opk 抛 KeyError
exif.camera_id(d); exif.camera_from_exif_metadata(d, data)
geo.TopocentricConverter(lat, lon, alt).to_topocentric(lat, lon, alt) -> (E,N,U); .to_lla(x,y,z)
geometry.rotation_from_opk(omega, phi, kappa)  # 弧度；世界(ENU)->相机(x右,y下,z前)
pygeometry.Pose: get_rotation_matrix()(世界->相机), get_origin(); pygeometry.Camera.get_K_in_pixel_coordinates(w,h)
dataset.DataSet(path)  # 无图时抛 IOError；新增后 load_image_list()；init_reference() 参考高度恒为 0，只定一次
```
- 默认配置：`five_point_algo_threshold 0.004`、`five_point_refine_rec_iterations 1000`、`five_point_reversal_check False`、`five_point_reversal_ratio 0.95`、`five_point_algo_min_inliers 20`、`processes 1`。
- 起算门槛：至少 30% 的同名点不能被纯旋转解释。仿真（垂直向下、平地、HFOV 73.7°）结果：B/H=0.10 → 约 0.05，0.15 → 约 0.25，0.20 → 约 0.40。所以参考帧选 B/H ≥ 0.2；门限可配置，并用真实数据复核。

## 5. 姿态约定与已验证公式（原样使用）
- `im_to_ground` 的模型：`d_world(ENU) = Rz(-yaw)·Rx(90°+pitch)·Ry(roll)·[xp, yp, -fp]ᵀ`，相机系 x 右、y 上、z 朝后；地面点 = C + d·h/(-d_z)；`denom = -d_z`，必须 > 0。
  - yaw：图像上方向的方位角，北 0°，顺时针为正；
  - pitch：-90° 为垂直向下；
  - roll：绕图像上方向轴的侧倾。
- roll=0 时与 OpenSfM `opk_from_ypr(..., apply_pitch_offset=True)` + `rotation_from_opk` 一致；roll≠0 时不一致。**矫正后的 R_wc 只能用 `ypr_from_R_wc` 转换后再交给 `im_to_ground`。**
```python
import numpy as np

def R_wc_from_ypr(yaw_deg, pitch_deg, roll_deg):
    """im_to_ground 约定的 yaw/pitch/roll -> OpenSfM 的世界(ENU)->相机(x右,y下,z前)旋转矩阵"""
    y, a, r = np.radians([-yaw_deg, 90.0 + pitch_deg, roll_deg])
    Rz = np.array([[np.cos(y), -np.sin(y), 0], [np.sin(y), np.cos(y), 0], [0, 0, 1]])
    Rx = np.array([[1, 0, 0], [0, np.cos(a), -np.sin(a)], [0, np.sin(a), np.cos(a)]])
    Ry = np.array([[np.cos(r), 0, np.sin(r)], [0, 1, 0], [-np.sin(r), 0, np.cos(r)]])
    M = Rz @ Rx @ Ry                      # 相机(x右,y上,z后) -> ENU
    return (M @ np.diag([1.0, -1.0, -1.0])).T

def ypr_from_R_wc(R_wc):
    """上式的逆：R_wc 的三行依次是相机 右/下/前 轴在 ENU 中的方向"""
    right, down, fwd = R_wc[0], R_wc[1], R_wc[2]
    up_img, back = -down, -fwd
    yaw = np.degrees(np.arctan2(up_img[0], up_img[1]))
    pitch = np.degrees(np.arctan2(up_img[2], np.hypot(right[2], back[2]))) - 90.0
    roll = np.degrees(np.arctan2(-right[2], back[2]))
    return yaw, pitch, roll
```
- 校验：`R_wc_from_ypr(0, -90, 0)` 三行为 `[1,0,0]`、`[0,-1,0]`、`[0,0,-1]`。
- 相对定向拼接：`R_new = cv2.Rodrigues(R)[0] @ R_ref_corrected`；新相机中心方向（参考相机系）= `normalize(-Rodrigues(R)ᵀ·t)`，尺度取 GPS 基线。
- 先验：`R0 = rotation_from_opk(*np.radians([omega, phi, kappa]))`。

## 6. 新增目录
```text
D:\opendronemap\cesium\
├─ AGENTS.md ; docs\ENV_REPORT.md, API_NOTES.md, BENCHMARK.md
├─ output\  既有 4 文件 ; output\live\<session>\{overlays,kml}\, manifest.json
├─ realtime\ live_mosaic.py(CLI) odm_env.py config.py watcher.py osfm_session.py
│            pose.py footprint.py state.py server.py tests\
├─ tools\replay.py   1 张/秒拷贝样例（--slow-write 分块慢写、--shuffle 乱序）
├─ run_live.bat / run_live.sh
└─ work\<session>\opensfm\ , work\<session>\images\（ASCII 化影像副本）
```

## 7. 分阶段实施（每阶段一个 git 提交）
- **M0 环境引导**
  - 文件：`odm_env.py`、`run_live.bat`。
  - 验证：`run_live.bat --selftest`，打印 ODM VERSION、OpenSfM 路径与版本标识（有提交号打提交号，否则打关键文件 sha1）、关键函数的 `inspect.signature`。
  - 验收：输出 `SELFTEST OK`；缺函数时给出中文报错，退出码非 0。
- **M1 重构 img2kml.py + 数学模块**，改动点：
  1. 顶层只保留 `math`、`pathlib`；PIL/pyexif/pyproj/astropy 改为在 `overlay_single` 内惰性导入；删除未使用的导入。
  2. `im_to_ground` 函数体一字不改；新增 `im_to_ground_checked`，在 denom≤eps 或 h≤0 时返回 None。
  3. 抽出 `write_kml(path, name, img_name, corners_lonlat, extended, mode="quad"|"box")`：quad 模式输出与原模板逐字节一致，新键只追加在后面；box 模式输出 `<LatLonBox>`。
  4. `overlay_single(file, output_dir=None, ground_alt=None, epsg=4498)`，默认值保持旧行为。
  - 新增 `pose.py`（第 5 节函数）、`tests/test_math.py`。
  - 验收：ODM 环境里 `import img2kml` 成功；用 `ast` 从原始快照取出旧 `im_to_ground`，与新版做 1000 组随机比对，差 <1e-9；ypr 往返误差 <1e-9°；与射线求交差 <1e-6 m；quad 模式 KML 字符串与原模板一致。
- **M2 监视与状态**
  - 文件：`watcher.py`、`state.py`、`replay.py`。
  - 验收：普通、慢写、乱序三种回放下，每个文件只入队一次，不会入队半截文件；kill 后 `--resume` 不重复处理。
- **M3 入库/特征/匹配/相对定向**
  - 验收：逐张处理 10 张；在 `BENCHMARK.md` 记录匹配数、相对定向方法、内点数、与先验的角差。
- **M4 窗口重建、门限、回退**
  - 验收：记录各状态占比；`sfm_window` 结果必须满足门限，超限的要降级。有条件时用同一批影像跑 ODM 批处理（`run --end-with opensfm`），对比位置差和航向差。
- **M5 足迹/出图/KML/manifest/HTTP**
  - 验收：`/api/overlays?since=0` 返回 JSON；PNG 北朝上、四周透明；合成测试角点像素误差 <1 px。
- **M6 前端实时模式 + 基准**
  - 修改 `viewer.html/config.js/README.md`。
  - 基准：`feature_process_size ∈ {1024,1600,2048}` × 本机支持的 `feature_type`，测各步耗时的中位数和 95 分位，据此定默认值；目标是单张中位数 ≤1 s。
  - 验收：回放 100 张无报错、图层数 ≤ maxLayers；刷新后能补齐；无参数打开时静态模式不变。
- **M7（可选，用户确认后再做）**：用 `reconstruct_from_prior + grow_reconstruction` 维护滑动局部地图，提高一致性；超出图层上限的旧图在服务器端合成一张底图。

## 8. 伪代码与关键片段
### 8.1 环境引导 `odm_env.py`
```python
def bootstrap(odm_root):
    odm_root = os.path.abspath(odm_root)
    if not os.path.isfile(os.path.join(odm_root, "opendm", "context.py")):
        raise EnvError(f"不是 ODM 根目录：{odm_root}")
    if not os.path.isdir(os.path.join(odm_root, "SuperBuild", "install", "bin", "opensfm", "opensfm")):
        raise EnvError("找不到 OpenSfM 包，ODM 安装不完整")
    if sys.platform.startswith("linux") and "tcmalloc" not in os.environ.get("LD_PRELOAD", ""):
        raise EnvError("Linux/Docker 请用 run_live.sh 启动（需 LD_PRELOAD tcmalloc）")
    sys.path.insert(0, odm_root)
    try:
        import opendm.context                          # 注册 sys.path 与 DLL 目录
        from opensfm import pymap, pygeometry, pysfm   # 编译模块冒烟
        from opensfm import features_processing, matching, reconstruction, tracking, exif, geo, geometry, dataset
    except Exception as e:
        raise EnvError(f"OpenSfM 导入失败：{e!r}；请用 run_live.bat 启动并检查 PATH/CONDA_PREFIX") from e
    return {"odm_version": open(os.path.join(odm_root, "VERSION")).read().strip(),
            "signatures": {n: str(inspect.signature(f)) for n, f in [
                ("match_images_with_pairs", matching.match_images_with_pairs),
                ("two_view_reconstruction_general", reconstruction.two_view_reconstruction_general),
                ("incremental_reconstruction", reconstruction.incremental_reconstruction)]}}
```
### 8.2 `run_live.bat`
```bat
@echo off
setlocal
if "%ODM_ROOT%"=="" set "ODM_ROOT=D:\opendronemap\odm_win"
if not exist "%ODM_ROOT%\run.bat" (echo [ERROR] ODM_ROOT 无效: %ODM_ROOT% & exit /b 2)
rem 按本机 run.bat 的写法激活环境；master 安装包为 win32env.bat
if exist "%ODM_ROOT%\win32env.bat" (call "%ODM_ROOT%\win32env.bat") else (echo [ERROR] 未找到环境脚本 & exit /b 2)
set "PYTHONPATH=%ODM_ROOT%;%~dp0"
set "PYTHONUTF8=1"
cd /d "%~dp0"
python -X utf8 -m realtime.live_mosaic --odm-root "%ODM_ROOT%" %*
```
### 8.3 文件写完判定 `watcher.py`
```python
def check_complete(path, cache, cfg):
    try: st = os.stat(path)
    except FileNotFoundError: return "gone"
    if st.st_size == 0: return "wait"
    key = (st.st_size, st.st_mtime_ns); prev = cache.get(path)
    if prev is None or prev[0] != key:
        cache[path] = (key, 1, time.monotonic()); return "wait"
    if prev[1] + 1 < cfg.stable_polls:                 # 默认 2
        cache[path] = (key, prev[1] + 1, prev[2]); return "wait"
    if time.monotonic() - prev[2] > cfg.write_timeout_s: return "timeout"   # 默认 30 s
    try:
        with open(path, "rb") as f: f.seek(max(0, st.st_size - 1024)); tail = f.read()
    except PermissionError: return "wait"              # Windows 写入方未关闭
    if b"\xff\xd9" not in tail: return "wait"
    return "ok" if cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_REDUCED_COLOR_8) is not None else "wait"
```
- 过滤规则：`.`/`~` 开头，或 `.tmp/.part` 结尾的文件忽略；文件名按 `fnmatch(name.upper(), cfg.pattern.upper())` 匹配。
- 入库前拷贝到 `work\<session>\images\<id>.JPG`：不同子目录出现同名文件时 id 加 `__d2`；同名文件被覆盖（大小、mtime 或前 1 MB 的 sha1 有变化）时加 `__v2`，并记录 `replaces`。
### 8.4 单图入库 `osfm_session.py`
```python
CONFIG_YAML = dict(processes=1, use_exif_size=False, feature_type="HAHOG", feature_process_size=1024,
    feature_min_frames=4000, matcher_type="FLANN", flann_algorithm="KDTREE", use_altitude_tag=True,
    align_method="orientation_prior", align_orientation_prior="vertical", optimize_camera_parameters=False,
    triangulation_type="ROBUST", bundle_outlier_filtering_type="AUTO", local_bundle_radius=0,
    bundle_max_iterations=20)   # 写入前按本机 opensfm.config 默认键过滤，未知键记日志

def ingest(self, image_path):
    name = os.path.basename(image_path)
    append_line(os.path.join(self.dir, "image_list.txt"), image_path)
    if self.data is None: self.data = dataset.DataSet(self.dir)   # 首张之后才能创建
    else: self.data.load_image_list()
    try:   # 参数写法以本机 actions/extract_metadata.py::_extract_exif 为模板
        with open(image_path, "rb") as fp:
            d = exif.extract_exif_from_file(fp, lambda: self.data.image_size(name), False, "perspective", name=name)
    except KeyError as e: raise SkipImage("no_altitude", repr(e))
    if "latitude" not in d.get("gps", {}): raise SkipImage("no_gps")
    d["gps"].setdefault("dop", self.cfg.gps_accuracy_m)            # 有 RTK *_std 时保留
    d["camera"] = exif.camera_id(d); self.data.save_exif(name, d)
    cams = self.data.load_camera_models() if self.data.camera_models_exist() else {}
    if d["camera"] not in cams:
        cams[d["camera"]] = exif.camera_from_exif_metadata(d, self.data); self.data.save_camera_models(cams)
    if not self.reference_ready: self.data.init_reference(); self.reference_ready = True
    return d
```
### 8.5 先验与候选帧 `pose.py`
```python
def prior_pose(d, ref, ground_alt, last_track_yaw):
    g = d["gps"]; C0 = np.array(ref.to_topocentric(g["latitude"], g["longitude"], g["altitude"]))
    if "opk" in d:
        o = d["opk"]; R0 = geometry.rotation_from_opk(*np.radians([o["omega"], o["phi"], o["kappa"]])); src = "opk"
    else:
        R0 = R_wc_from_ypr(last_track_yaw or 0.0, -90.0, 0.0); src = "nadir_assumed"
    return C0, R0, C0[2] - ground_alt, src

def select_candidates(new, done, poses, cfg):
    Cn, _, Hn, Gs = poses[new]                     # Gs = 地面短边长 = H*min(W,Himg)/fp
    out = [done[-1]] if done else []               # 上一帧必选
    scored = []
    for im in reversed(done[-cfg.search_last_n:]):
        B = float(np.hypot(*(poses[im][0][:2] - Cn[:2])))
        if 1.0 - B / max(Gs, 1e-6) < cfg.min_overlap: continue          # 0.5
        r = B / max(Hn, 1e-6)
        if cfg.bh_min <= r <= cfg.bh_max: scored.append((abs(r - cfg.bh_target), im))   # [0.2,0.5], 0.3
        elif time_gap(im, new) > cfg.strip_gap_s: scored.append((r + 1.0, im))         # 邻航带
    for _, im in sorted(scored):
        if im not in out: out.append(im)
        if len(out) >= cfg.k_candidates: break      # 5
    return out
```
### 8.6 匹配与相对定向
```python
m = matching.match_images_with_pairs(data, {}, exifs, [(new, c) for c in cands])
matching.save_matches(data, [new], m)
for (a, b), mm in m.items():
    if len(mm) < cfg["robust_matching_min_match"]: continue
    ref = b if a == new else a
    i_new, i_ref = (mm[:, 0], mm[:, 1]) if a == new else (mm[:, 1], mm[:, 0])
    p_ref = data.load_features(ref).points[i_ref, :2]; p_new = data.load_features(new).points[i_new, :2]
    if baseline_ratio(ref, new) >= cfg_rt.bh_min_rel:                    # 0.12
        R, t, inl, rep = reconstruction.two_view_reconstruction_general(p_ref, p_new, cam_ref, cam_new,
            cfg["five_point_algo_threshold"], cfg["five_point_refine_rec_iterations"],
            cfg["five_point_reversal_check"], cfg["five_point_reversal_ratio"])
        method = rep.get("method") if R is not None else "failed"
    else:
        R, inl = reconstruction.two_view_reconstruction_rotation_only(p_ref, p_new, cam_ref, cam_new,
            cfg["five_point_algo_threshold"]); t, method = None, "rotation_only"
    rel.append(Rel(ref, len(mm), len(inl), method, R, t))
```
- 诊断量：`Rodrigues(R)` 与 `R0_new @ R0_ref.T` 的夹角；平移方向 `normalize(-Rodrigues(R).T @ t)` 与 GPS 基线方向的夹角。
### 8.7 窗口重建取位姿
```python
window = [new] + cands[: cfg.window_size - 1]                            # 6
feats, cols, segs, insts, depths = tracking.load_features(data, window)
tm = tracking.create_tracks_manager(feats, cols, segs, insts, dict(tracking.load_matches(data, window)),
                                    data.config["min_track_length"], depths)
report, recs = reconstruction.incremental_reconstruction(data, tm)
recs = [r for r in recs if new in r.shots]
if recs:
    rec = max(recs, key=lambda r: len(r.shots)); pose = rec.shots[new].pose
    win = dict(R_wc=np.array(pose.get_rotation_matrix()), C=np.array(pose.get_origin()), n=len(rec.shots))
```
- 先确认 `incremental_reconstruction` 有无写盘副作用（report、reconstruction.json）。如果有，不要让它覆盖 session 文件。
### 8.8 门限与回退
```python
def decide(prior, win, rel, bias, corrected, cfg):
    tol = max(3 * cfg.gps_accuracy_m, 0.1 * prior.H)
    def ok(C, R):
        dyaw = wrap180(ypr_from_R_wc(R)[0] - ypr_from_R_wc(prior.R)[0])
        return abs(dyaw) <= cfg.max_dyaw_deg and angle(R[2], prior.R[2]) <= cfg.max_tilt_deg \
               and np.linalg.norm(C - prior.C) <= tol                     # 20° / 10°
    if win and ok(win["C"], win["R_wc"]): return "sfm_window", win["C"], win["R_wc"]
    b = best(rel, ("5_point", "plane_based"), cfg.min_rel_inliers)        # 30
    if b and b.ref in corrected:
        R = cv2.Rodrigues(b.R)[0] @ corrected[b.ref].R
        C = prior.C + (corrected[b.ref].C - priors[b.ref].C)              # GPS + 参考帧位置改正量
        if ok(C, R): return "relative_chain", C, R
    b = best(rel, ("rotation_only",), cfg.min_rel_inliers)
    if b and b.ref in corrected:
        R = cv2.Rodrigues(b.R)[0] @ corrected[b.ref].R
        if ok(prior.C, R): return "rotation_only", prior.C, R
    if bias and bias.age_s <= cfg.bias_max_age_s: return "prior_bias", prior.C + bias.dC, bias.dR @ prior.R
    return "prior", prior.C, prior.R
```
- 每次 `sfm_window` 或 `relative_chain` 成功后，更新 `bias`：`dC` 和 `dR = R_corr @ R_prior.T` 都做指数滑动平均（α=0.3）。
### 8.9 四角与单应出图 `footprint.py`
```python
def footprint_enu(R_wc, C, ground_alt, fp, W, H, cfg):
    yaw, pitch, roll = ypr_from_R_wc(R_wc); h = C[2] - ground_alt
    if h <= cfg.min_agl_m: raise FootprintError("agl")                     # 5 m
    out = {}
    for k, (xp, yp) in {"ul": (-W/2, H/2), "ur": (W/2, H/2), "lr": (W/2, -H/2), "ll": (-W/2, -H/2)}.items():
        d = R_wc.T @ np.array([xp, -yp, fp])
        if -d[2] / np.linalg.norm(d) < np.sin(np.radians(cfg.min_ray_depression_deg)):  # 10°
            raise FootprintError("ray_not_downward")
        xy = im_to_ground_checked(xp, yp, pitch, roll, yaw, x_cam=C[0], y_cam=C[1], h_cam=h, fp=fp)
        if xy is None: raise FootprintError("denom")
        out[k] = xy
    if max(np.hypot(x - C[0], y - C[1]) for x, y in out.values()) > cfg.max_range_factor * h:  # 6
        raise FootprintError("too_large")
    if polygon_area(out) < 1.0 or not is_convex(out): raise FootprintError("degenerate")
    return out

def warp_to_geographic(img, ll, max_side):           # ll[k] = (lat, lon)
    w = min(v[1] for v in ll.values()); e = max(v[1] for v in ll.values())
    s = min(v[0] for v in ll.values()); n = max(v[0] for v in ll.values())
    c = np.cos(np.radians((s + n) / 2)); wm, hm = (e - w) * c * 111320.0, (n - s) * 110540.0
    k = max_side / max(wm, hm); Wo, Ho = max(2, round(wm * k)), max(2, round(hm * k))
    small = downscale_long_side(img, int(max_side * 1.5)); hs, ws = small.shape[:2]
    src = np.float32([[0, 0], [ws, 0], [ws, hs], [0, hs]])
    dst = np.float32([[(ll[q][1] - w) / (e - w) * Wo, (n - ll[q][0]) / (n - s) * Ho] for q in ("ul", "ur", "lr", "ll")])
    out = cv2.warpPerspective(cv2.cvtColor(small, cv2.COLOR_BGR2BGRA), cv2.getPerspectiveTransform(src, dst),
                              (Wo, Ho), borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0))
    return out, (w, s, e, n), (Wo, Ho)
```
- 焦距：`fp = cam.get_K_in_pixel_coordinates(W, H)[0, 0]`（复核 ≈ focal×max(W,H)）。角点经纬度用 `ref.to_lla(x, y, ground_alt)[:2]`。PNG 用 `imencode(...).tofile` 写成 `<id>_r<rev>.png`。
- ≤2 km 范围内把 ENU 平面当作经纬度线性近似，误差远小于 GPS 误差。足迹计算忽略镜头畸变，写入 README 的已知限制。
### 8.10 manifest 与 HTTP
```json
{"id":"DJI_..._0001_V","seq":12,"rev":1,"status":"sfm_window","png":"/output/live/<s>/overlays/<id>_r1.png",
 "kml":"/output/live/<s>/kml/<id>.kml","rect":[0,0,0,0],"tile_size":[0,0],"quad":[[0,0],[0,0],[0,0],[0,0]],
 "pose_prior":{"lat":0,"lon":0,"alt":0,"yaw":0,"pitch":0,"roll":0,"src":"opk"},"pose":{"...":0},
 "delta":{"pos_m":0,"dyaw_deg":0,"tilt_deg":0},"rel":[{"ref":"...","method":"5_point","n_inl":0}],
 "timing_ms":{"features":0,"match":0,"relative":0,"window":0,"warp":0},"lag_s":0,"msg":""}
```
```python
class Handler(SimpleHTTPRequestHandler):
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/api/overlays":
            since = int(urllib.parse.parse_qs(u.query).get("since", ["0"])[0])
            body = json.dumps(STATE.snapshot_since(since)).encode("utf-8")   # {"session","server_seq","items"}
            self.send_response(200); self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store"); self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body); return
        return super().do_GET()
srv = ThreadingHTTPServer(("127.0.0.1", cfg.port), functools.partial(Handler, directory=r"D:\opendronemap\cesium"))
```
- manifest 采用原子写：先写 `.tmp`，再 `os.replace`。另提供 `/api/status`，返回队列长度、耗时、各状态计数。
### 8.11 viewer.html 实时模式（原静态逻辑包进 `if (!LIVE) {...}`）
```js
var liveCfg = Object.assign({enabled:false, apiUrl:'/api/overlays', pollMs:1000, maxLayers:60, follow:false}, cfg.live || {});
var LIVE = liveCfg.enabled || new URLSearchParams(location.search).has('live');
if (LIVE) {
  var layers = new Map(), since = 0, flown = false;
  function upsert(it) {
    var old = layers.get(it.id); if (old && old.rev >= it.rev) return;
    var rect = Cesium.Rectangle.fromDegrees(it.rect[0], it.rect[1], it.rect[2], it.rect[3]);
    var layer = viewer.imageryLayers.addImageryProvider(new Cesium.SingleTileImageryProvider({
      url: it.png, rectangle: rect, tileWidth: it.tile_size[0], tileHeight: it.tile_size[1]}));
    if (old) viewer.imageryLayers.remove(old.layer, true);
    layers.set(it.id, {layer: layer, rev: it.rev, seq: it.seq});
    if (!flown || liveCfg.follow) { viewer.camera.flyTo({destination: rect}); flown = true; }
  }
  function enforceCap() {
    var arr = Array.from(layers.entries()).sort(function(a, b){ return a[1].seq - b[1].seq; });
    while (arr.length > liveCfg.maxLayers) { var x = arr.shift(); viewer.imageryLayers.remove(x[1].layer, true); layers.delete(x[0]); }
  }
  function poll() {
    fetch(liveCfg.apiUrl + '?since=' + since, {cache: 'no-store'})
      .then(function(r){ if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(function(j){ j.items.sort(function(a,b){return a.seq-b.seq;}).forEach(function(it){
          since = Math.max(since, it.seq); if (it.png) upsert(it); }); enforceCap(); })
      .catch(function(e){ console.warn('poll failed', e); })
      .finally(function(){ setTimeout(poll, liveCfg.pollMs); });
  }
  poll();
}
```
- 可选：用 `viewer.entities.add({polyline:{positions, clampToGround:true}})` 画先验轮廓（红）和矫正轮廓（绿）。图片加载失败时监听 `provider.errorEvent`，加 `?t=` 重试 3 次。刷新页面后从 `since=0` 拉全量。
- 静态模式修正：改为 `Cesium.SingleTileImageryProvider.fromUrl(dataUrl, {rectangle}).then(p => viewer.imageryLayers.addImageryProvider(p))`；`rotateImage` 增加 `maxSide`（默认 4096），先降采样再旋转。

## 9. 既有 4 个文件的修改
| 文件 | 改什么 | 为什么 | 向后兼容 |
|---|---|---|---|
| img2kml.py | 惰性导入；删未用导入；新增 `im_to_ground_checked`、`write_kml`；`overlay_single` 加 `ground_alt/epsg` 关键字 | ODM 环境可导入、复用 | `im_to_ground` 原样；CLI 和默认值不变；KML 逐字节回归 |
| viewer.html | 实时模式；静态模式改 `fromUrl` + 降采样 | 1.104 起构造函数需宽高；性能 | 无 `?live` 且 `live.enabled=false` 时走原逻辑 |
| config.js | 加 `live:{enabled:false, apiUrl, pollMs:1000, maxLayers:60, follow:false}`、`staticMaxSide:4096` | 配置入口 | 保留 `basePath/kmlFiles` |
| README.md | 追加实时模式章节：启动、状态含义、已知限制（平地假设、忽略畸变、AGPL） | 文档 | 原文保留 |

## 10. 边界条件（触发 / 检测 / 处理 / 状态）
| # | 触发 | 检测 | 处理 | 状态 |
|---|---|---|---|---|
| 1 | 文件未写完/截断 | 8.3 判定 | 等待；超时放弃 | skipped:incomplete |
| 2 | 0 字节/临时文件/非图像 | 大小、文件名、imdecode | 忽略 | skipped:not_image |
| 3 | 混有 `_T/_W/_Z` | 文件名模式 + EXIF model | 默认只处理 `*_V.JPG`；不同型号各建 camera | skipped:pattern |
| 4 | 同名覆盖 | 大小/mtime/sha1 变化 | 以 `__v2` 入库，记 replaces | replaced |
| 5 | 处理前被删 | FileNotFoundError | 丢弃 | skipped:gone |
| 6 | 中文/空格路径、不同子目录同名 | 任意路径 | fromfile/imdecode；拷贝到 ASCII 目录；同名加 `__d2` | renamed |
| 7 | EXIF Orientation≠1 | exif orientation | 核实 OpenSfM 是否按 orientation 旋转；不确定则跳过 | skipped:orientation |
| 8 | 启动时目录已有影像 / 乱序到达 | 首次扫描；capture_time 倒序 | 按 capture_time 排序入队；“上一帧”取时间最近者 | out_of_order |
| 9 | 程序重启 | session 已存在 | `--resume`：已完成的跳过，features 不重算 | resumed |
| 10 | 无 GPS / 有经纬度无高度 | 无 latitude / KeyError | 不贴图，只记录 | skipped:no_gps / no_altitude |
| 11 | 无云台姿态 | 无 opk | 假设垂直向下，yaw 取航迹方向，并告警 | prior_src=nadir_assumed |
| 12 | 高度基准不明 | 无 relative_altitude | 地面高程：`--ground-alt` → 首张 Absolute−Relative → GPSAltitude−30 并告警 | ground_src |
| 13 | 航高 ≤5 m | h 检查 | 不出图 | skipped:agl |
| 14 | RTK 与非 RTK | 是否有 `*_std` | 有就保留；无则 dop=3；门限随之变化 | — |
| 15 | 经度超出 114°–120°E | 旧 EPSG:4498 | 新流程用 ENU 不受影响；旧 CLI 告警 | warn:epsg |
| 16 | 第一张图 | 无已处理影像 | 用先验出图 | prior |
| 17 | 悬停/原地转向/基线短 | B/H<0.12 | 只做纯旋转定向 | rotation_only |
| 18 | 匹配太少（水面、模糊、过曝） | 所有像对 <20 | 用偏差改正后的先验 | prior_bias/prior |
| 19 | 转弯/换航带重叠不足 | overlap<0.5 | 扩到邻航带，仍无则先验 | — |
| 20 | 平面双解、重复纹理误匹配 | 门限超限、内点率低 | 降级 | rejected:gate |
| 21 | 窗口重建不含新图/多个子重建 | new 不在 shots 中 | 取含新图的最大子重建，否则 relative_chain | — |
| 22 | 尺度退化 | 窗口内 GPS 跨度 <1 m | 跳过窗口重建 | rotation_only |
| 23 | 焦距/畸变未知 | camera 来自 EXIF | `optimize_camera_parameters: no` | — |
| 24 | 单张 >1 s，积压 | 队列长度、lag_s | `--backlog-policy all` 全做并报延迟；或 `latest`：lag>5 s 时只发布先验 | prior_backlog |
| 25 | 缓存/磁盘/内存增长 | 每 50 张统计 | `matching.clear_cache()`；只保留每张最新 rev | /api/status |
| 26 | 角点射线不朝下、足迹过大、四边形退化 | 俯角<10°、距离>6h、面积<1 m² 或非凸 | 不出图 | skipped:footprint |
| 27 | 图层增长、加载失败 | layers.size、errorEvent | 超过 maxLayers 删最旧；失败重试 3 次 | — |
| 28 | CDN/OSM 不可达、用 file:// 打开 | `window.Cesium` 未定义；protocol 为 file: | 页面给中文提示；README 说明如何本地化 Cesium | — |
| 29 | ODM 缺失/导入失败、tcmalloc 未预加载、端口被占 | bootstrap 异常、OSError | 打印决策表和修复指引，退出码 2 | — |

## 11. 配置默认值
`pattern=*_V.JPG`；`poll_interval_s=0.5`；`stable_polls=2`；`write_timeout_s=30`；`gps_accuracy_m=3`；`feature_type=HAHOG`；`feature_process_size=1024`；`feature_min_frames=4000`；`k_candidates=5`；`window_size=6`；`bh_min/bh_target/bh_max/bh_min_rel=0.2/0.3/0.5/0.12`；`min_overlap=0.5`；`strip_gap_s=20`；`search_last_n=300`；`min_rel_inliers=30`；`max_dyaw_deg=20`；`max_tilt_deg=10`；位置门限 `max(3×gps, 0.1×H)`；`bias_max_age_s=30`；`min_agl_m=5`；`min_ray_depression_deg=10`；`max_range_factor=6`；`overlay_max_side=1536`；`backlog_policy=latest`；`max_lag_s=5`；`publish_prior_first=true`；`port=8080`。

## 12. 测试
- 单元测试：`python -m unittest discover -s realtime/tests -v`，覆盖 test_math、test_watcher、test_candidates（直线、悬停、转弯、双航带）、test_footprint、test_kml（用 xml.etree 读回四角和 rotation_deg）、test_state、test_decide。
- 集成测试：`tools/replay.py --src <样例> --dst <监视目录> --rate 1`；之后运行 `python -m realtime.report --session <id>`，输出状态占比、各步耗时的中位数和 95 分位、lag。
- 回归：在原环境运行 `python output\img2kml.py <目录>`，输出须逐字节一致；无参打开 viewer.html，显示须与原来一致。

## 13. 交付物
代码（`realtime\*`、`tools\replay.py`、`run_live.bat/.sh`、修改后的 4 个文件）、`AGENTS.md`、`docs\ENV_REPORT.md`、`API_NOTES.md`、`BENCHMARK.md`、README 新章节。每个阶段一个提交，提交信息写明阶段号和验收结果。

## 14. 必须停下来问用户的情况
1. 找不到样例影像，或样例没有 GPS 或大疆云台 XMP。
2. 路线 A–C 都得不到能 `import opensfm` 的环境。不要擅自做源码构建。
3. 本机 OpenSfM 缺少第 4.3 节的核心函数，或签名差异大到需要改方案。
4. 需要管理员权限、需要安装 Docker Desktop，或要下载超过 1 GB 的内容。
5. 基准显示 `feature_process_size=1024` 时单张中位数仍 >3 s。
6. 用户给的监视目录、地面高程、输出位置与默认值冲突。

其它问题按“以本机源码为准、记录差异、选最保守方案”自行处理。
~~~

------

## 三、需要用户确认的假设

1. **监视目录**：默认 `D:\opendronemap\incoming`，只看顶层，不递归。
2. **只处理可见光 `\*_V.JPG`**，忽略 `_T`（热红外）和 `_W/_Z`（广角/变焦）。
3. **ODM 环境**：默认把 `ODM_Setup_3.6.2.exe` 静默装到 `D:\opendronemap\odm_win`；本机已有安装就直接用。能否接受 Docker 作为备选？
4. **地面高程**：默认取起飞点高程（`AbsoluteAltitude − RelativeAltitude`），即假设作业区是与起飞点大致等高的平地。
5. **影像**：近似垂直向下、带大疆云台 XMP。请告知样例影像目录（附件里没有影像）。可以用D:\yancheng_compressed\wz_flight2这里的
6. **浏览器与程序在同一台电脑**，并且能访问 Cesium CDN 和 OSM 底图。
7. **实时性**：图到后约 2 s 先显示先验图，之后替换为矫正图；积压时允许跳过部分图的 SfM。
8. **仅内部使用**：旧的静态模式和 `img2kml.py` CLI 保持不变，不涉及 AGPL 的对外分发。

------

## 四、核实情况与注意事项

- 发布物

  ：

  - GitHub Releases 显示最新版是 3.6.2（2026-08-12，提交 47f41f1）。3.6.1 的说明称 3.6.0 “build never produced artifacts”。
  - ODM 的 `RELEASE.md` 写明 Release 里唯一的附件是 `ODM_Setup_<version>.exe`；Docker 标签分为 `:edge/:edge-gpu`（master）、`:latest/:<version>`、`:<version>-gpu/:gpu`。
  - 安装包 244.9 MB 这个数字只出现在 SourceForge 镜像的搜索摘要里，GitHub 页面上没有确认。

- master 与 3.6.2 的差异

  ：

  - NodeODM 的 PR 写道：“has to happen after the 3.6.2 release due to the pixi switch”。
  - Docker Hub 上 `opendronemap/odm:3.6.2` 的 ENTRYPOINT 是 `["python3" "/code/run.py"]`（压缩后 599.94 MB；`-gpu` 版 3.04 GB）。
  - 由此推断正式发布物早于 pixi 迁移。这只是推断，所以 Prompt 要求“以本机为准”。
  - master 的 `innosetup.iss` 近期改过（现为 157 行，早先的摘要是 162 行）。

- 静默安装

  ：

  - Inno Setup 的标准开关 `/VERYSILENT`、`/SUPPRESSMSGBOXES`、`/DIR=`、`/CURRENTUSER` 都适用；ODM 的 iss 设了 `PrivilegesRequired=lowest`、`PrivilegesRequiredOverridesAllowed=commandline`、`DefaultDirName=C:\ODM`。
  - VC++ 运行库的安装在非管理员下可能触发 UAC，这是推断。

- CesiumJS

  ：

  - CesiumJS 1.104 的 CHANGES.md 写明：“SingleTileImageryProvider constructor parameters options.tileHeight and options.tileWidth became required in CesiumJS 1.104… Provide options.tileHeight and options.tileWidth, or use SingleTileImageryProvider.fromUrl instead”。PR #11075（作者 ggetz）同时实现了 “allowing lazy-loading for SingleTileImageryProvider if tileWidth and tileHeight are provided to the constructor”。
  - Cesium 社区帖子《SingleTileImageryProvider loading many images》中，有用户报告 “loading more than 200 images crashes the client. The images are small (<300kB)”，同帖还提到 100×6 张图占用了 15.8 GB 内存。Kevin Ring 在《many imagery layers》帖中说明：WebGL “only guarantees that 8 texture units will be available to the fragment shader”，每个图层可能占 2–3 个纹理，而 “Layers that are not shown will not count against the texture limit”。默认上限 60 是保守值，需要实测校准。

- 大疆元数据

  ：

  - `RelativeAltitude` 是相对起飞点的高度；`AbsoluteAltitude` 多为气压高度，与椭球高相差 5–50 m 很常见，所以地面高程取法只在平地近似成立。
  - 文件名后缀：`_T` 热红外，`_V` 可见光，`_W/_Z` 广角/变焦。

- **同类系统**：Kern、Bobbe、Khedar、Bestmann 的《OpenREALM: Real-time Mapping for Unmanned Aerial Vehicles》（arXiv:2009.10492，2020-09-22）写道：“Different modes of operation allow OpenREALM to perform simple stitching assuming an approximate plane ground, or to fully recover complex 3D surface information… In all modes incremental progress of the resulting map can be viewed live”。其中模式 1 面向 DJI 等现成硬件。Map2DFusion（IROS 2016）基于单目 SLAM 做实时拼图。本方案相当于“平面假设 + SfM 位姿矫正”的轻量版。**没有找到可靠的台式机 CPU 上 OpenSfM 单张耗时数据**，因此列为 M6 的必测项。

- **测试数据**：ODMdata 里有 aukerman（77 张）、mygla（29 张）等数据集，但没核实它们是否带大疆云台 XMP，建议优先用你自己的序列。

- **Codex 提示词**：OpenAI 文档说明 Codex 开工前会读 `AGENTS.md`，嵌套更深的文件优先，直接写在提示里的指令又优先于 `AGENTS.md`；`AGENTS.md` 宜短而准。所以持久规则写进 `cesium\AGENTS.md`，任务细节留在 Prompt 里。

- **其它**：Python 官方文档 http.server 页面的警告原文是：“http.server is not recommended for production. It only implements basic security checks.”；OpenCV 在 Windows 上不支持非 ASCII 路径，通用解法是 `imdecode(np.fromfile(...))`。

- **未独立复核**：OpenSfM 1187711 的逐函数签名和第 5 节的数值验证，本次检索无法直接打开该提交的源码，沿用你的核实结论。