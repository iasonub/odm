# 修复“相邻照片不拼接”：GPS 没错，错的是尺度和姿态（附给 Codex 的修复 Prompt）

GPS 没有问题，问题出在程序上：它没有读到相对高度，就假设“航高 = 30 m”，而实际航高约 126 m，所以每张贴图只有实际大小的约 1/4.75；另外它从不使用相对定向求出的尺度，也没有可靠的相机姿态，于是明显重叠的 X_006_00048 和 X_006_00049 被画成了两块相隔约 25 m 的小图。

## TL;DR

- **根因**：经纬度和影像内容是对得上的。真正的错误有两个：一是尺度，程序没有相对高度时按“首张 GPS 高度 − 30 m”当地面，即航高 30 m，实测离地高度约 126 m；二是缺少姿态，这批照片没有 XMP、没有姿态角，程序只能按正下视加航迹方向去猜。修复办法：用“相对定向 + 两张图的 GPS 基线”算出尺度、地面高程和绝对姿态，位置仍然用 GPS；尺度没确定之前不贴图，估计值变了就重贴。
- **能不能直接拿 GPS 高度当离地高度？不建议作为修复。**这样做等于现有参数 `--ground-alt 0`。实测离地高度约 126 m，GPS 高度是 138–139 m，大了 9–10%，而且每条接缝还会错开约 4–5 m。如果只想先快速看一下效果，`--ground-alt 12` 更接近实际。
- **下一步**：先把 `realtime_fix_reference.zip` 解压到 `D:\opendronemap\cesium\realtime_fix_reference\`（与 `realtime\`、`output\` 平级），再把下面整段 Prompt 交给 Codex。改完后**必须新建 session**：旧 session 的地面高程是假设出来的，新代码会拒绝恢复它。

## 对 Codex 两份文档的评价

**诊断文档（结论“假设航高 30 m 导致尺度错误”）：数字对，结论对，但不完整。**

- 它给的数字与我从截图反算的结果一致：
  - GPS 间距 42.03 m，程序算出的离地高度 26.31 / 26.80 m，边缘缺口 25.38 m；
  - 单应估计的重叠约 45%（我测的航向重叠约 44%）；
  - 匹配 178 对、内点 177 个，说明相对定向本身是成功的。
- 它漏掉了另外六个问题（下文 RC2–RC7）：
  - 相对定向的内点被丢掉，尺度从不回传；
  - 候选帧筛选用的是错误的足迹，而且门限 0.5 过严；
  - 窗口 SfM 对这台相机结构性地起不了步；
  - 没有姿态时只能“猜”；
  - 贴图只有 rev 0/1 两个版本，不会重投影；
  - 没有接缝指标。
- 只把高度改对还不够。模拟显示，即使给出完全正确的地面高程，只要相机有 3°/7° 的固定俯仰，相邻航带的接缝仍有 15.8 / 33.7 m。

**世界地形文档（建议接入 Cesium World Terrain）：不是这次的修复，列为非目标。**

- 贴图在 Cesium 里按经纬度矩形放置。`SingleTileImageryProvider` 按地理投影（WGS84/EPSG:4326）渲染，影像层铺在球面或地形表面上。
- 地形只改变“铺在哪个曲面上”，不改变贴图四角的经纬度，所以缺口一个像素也不会变。
- `createWorldTerrainAsync()` 走的是 Cesium ion。CesiumJS 参考文档的 Ion 命名空间写明：“An ion access token is only required if you are using any ion related APIs. A default access token is provided for evaluation purposes only.”

------

## 给 Codex 的 Prompt

````
# 任务：修复 OpenDroneMap/OpenSfM 实时定向 + Cesium 贴图的“尺度错误 / 姿态缺失 / 贴图不重投影”问题

你在用户的 Windows 机器上工作，工程根目录 D:\opendronemap\cesium\。请先通读本 Prompt，再读代码，再动手。凡是本 Prompt 没有贴出、你需要改的文件（footprint.py、state.py、report.py、watcher.py、server.py、output/viewer.html、tools/replay.py、现有测试），一律以本机代码为准核对并适配，不要凭空假设它们的接口。

## 背景与约定（已核实）
- 目录：realtime\（config.py、pose.py、osfm_session.py、live_mosaic.py、footprint.py、state.py、report.py、watcher.py、server.py、odm_env.py、测试）、output\（viewer.html、img2kml.py、config.js、README.md、live\<session>\overlays|kml）、work\<session>\（session.json、images、opensfm）、tools\replay.py、tools\check_viewer.cjs、docs\BENCHMARK.md。
- 启动：在激活的 ODM 环境里 `python -m realtime.live_mosaic --watch <目录> [--ground-alt X] [--session S] [--resume] ...`，浏览器打开 http://127.0.0.1:8080/output/viewer.html?live=1。
- 流程：watcher 发现新图 → worker 线程 Session.ingest()（读 EXIF，建先验位姿）→ 发布 rev 0 贴图 → 排队 Session.orient()（OpenSfM 特征、select_candidates 选参考帧、matching.match_images_with_pairs、reconstruction.two_view_reconstruction_general，可选窗口 incremental_reconstruction）→ pose.decide() → footprint_enu() 求四角 → warp_to_geographic() 出 PNG → State.publish() → viewer 轮询显示。
- OpenSfM：ODM master（VERSION 3.6.2）内置，提交 118771173cdf2ece8869f8b4e363d56a3d0b0c5c，位于 <ODM>/SuperBuild/install/bin/opensfm/opensfm/；本机版本可能更旧（已有 inspect.signature 兼容垫片，保留）。
- 坐标约定：相机系 x 右 / y 下 / z 前；世界系 ENU；R_wc 为世界→相机；R_wc_from_ypr(yaw,pitch,roll) / ypr_from_R_wc(R) 采用 im_to_ground 约定（yaw = 图像“上方”的方位角，pitch = −90 为正下视）。
- two_view_reconstruction_general(p_ref, p_new, cam_ref, cam_new, threshold, iterations, check_reversal, reversal_ratio) 返回 (R 旋转向量或 None, t 或 None, 内点下标, report)，含义 x_new = Rodrigues(R)·x_ref + t，t 无尺度（已对照 OpenSfM 源码：返回 cv2.Rodrigues(R_curr.T) 与 -R_curr.T·t_curr，即第二个相机的 OpenSfM 位姿）。

## 数据事实
- 相机 Make ShareUAV，Model S6100_X_40（赛尔 6100 系列，61 MP 全画幅，40 mm 定焦）；原始 9552×6368，监视目录 D:\yancheng_compressed\wz_flight2 中是 4 倍降采样的 2388×1592；FocalLength 40 mm、FocalLengthIn35mmFilm 40 → f ≈ 2653.3 px；tan(半视场) = 0.45 × 0.30。
- GPS：33.317°N、120.291°E（江苏盐城，平坦农田）；X_006_00038 高度 144.657 m，X_006_00048/00049 约 138–139.5 m；GPSAltitudeRef 为空（ASCII NUL），GPSImgDirection 为 NaN；没有 XMP、没有姿态、没有相对高度；Orientation = 1。
- 现象：明显重叠的 X_006_00048 与 X_006_00049 显示为两个相距约 25 m 的小贴图。
- 从截图反算：同名点视差 884 px（图高 1592 px）→ 航向重叠约 44%；GSD = 42.03 m / 884 px = 4.76 cm/px；离地高度 ≈ 126.2 m（±5%）；足迹 ≈ 113.6 × 75.7 m；需要放大 4.75×；地面高程约 12–13 m（±6–8 m，与 GPS 高度同一基准）；两图尺度比 1.02、相对旋转 −0.8°。程序当前算的离地高度是 26.31 / 26.80 m，足迹 23.68×15.79 m。结论：GPS 水平位置正确，错的是尺度与姿态。

## 不要做的事
1. 不要再引入任何假设的高度（包括“GPS 高度减某个常数”“GPS 高度当航高”）。尺度未知时就不出 PNG。
2. 不要为了通过测试或验收而放松任何门限或测试阈值；达不到就如实报告。
3. 不要改动与本问题无关的行为（watcher 轮询、服务器、KML 导出、DJI/OPK 数据的处理路径等）。
4. 不要接入 Cesium World Terrain / DEM（它不改变贴图经纬度，不能修复缺口，还需要 ion token）。
5. 不要把 realtime_fix_reference 里的空 __init__.py 拷进工程。

## ① 需要修改的具体文件路径和方法名称

| 文件 | 方法 / 位置 | 改什么 |
|---|---|---|
| realtime/pair_geometry.py（新增） | unit, triangulate_midpoint, fit_plane_ransac, homography_candidates, _geometry_for, estimate_pair_geometry, similarity_geometry, ground_points, seam_error, seam_closing_ground, DEFAULTS | 像对地理定向：尺度、地面高程、绝对姿态；接缝误差与接缝闭合高度 |
| realtime/ground_model.py（新增） | GroundModel | 地面高程来源优先级、滑动中位数、是否需要重投影、持久化 |
| realtime/config.py | Config | min_overlap 0.5→0.2（含义改为面积重叠率）；新增尺度/地面/像对/积压字段 |
| realtime/pose.py | 顶部常量 PRIOR_LIKE / GEOREFERENCED、is_georeferenced；Rel（加 geom/b_ref/b_new）；prior_pose（返回值）；overlap_fraction（新增）；select_candidates（重写）；absolute_pose_ok、_gate、decide_ex、decide（兼容包装）、_pair_ref_rotation、settle_pair（新增） | 新状态机、新门限、选帧用真实足迹 |
| realtime/osfm_session.py | import；Session.__init__；ground_alt / ground_src（只读属性）；agl、footprint、_init_ground（新增）；Session.ingest；_georeference_pair（新增）；Session.orient | 删除“GPS−30 m”兜底；保留内点方位向量并做像对地理定向；窗口 SfM 只在有姿态时尝试 |
| realtime/live_mosaic.py | parser（--assumed-agl，--ground-alt help）；main（互斥/负值检查）；restore_work；run（import、旧 session 拒绝恢复）；worker 开头、save_session；render（记录字段）；publish_tile、reproject_stale、heading_hint、same_pose、usable_bias、pair_summary（新增内部函数）；入库分支；定向分支 | 等尺度、重投影队列、settle_pair、积压降级 |
| realtime/footprint.py（未见，需核对） | footprint_enu(R, C, ground_alt, focal, w, h, cfg) | 确认只用传入的 ground_alt，不从 Pose.H 另算航高；FootprintError 的导入路径 |
| realtime/state.py（未见，需核对） | publish / set_runtime / 序列化 | 允许无 png 的记录、rev > 1；新增字段 ground_alt_enu / ground_src / ground_settled / agl_m / ground_pairs / seam / rel[].geom；运行时字段 ground_pairs / ground_spread_m；必须输出合法 JSON |
| realtime/report.py（未见，需核对） | 统计输出 | 新状态计入统计；输出接缝中位数 / p90、地面估计 |
| output/viewer.html（未见，需核对） | 图层管理、图例、状态栏 | 无 png 不建图层；同 id rev 增大时替换图层；新状态图例；状态栏显示地面高程 / 航高 / 接缝；图层上限 60 与 reproject_last_n 一致 |
| tools/replay.py（未见，需核对） | 参数透传 | 透传 --assumed-agl；结束时打印统计 |
| 测试 | 新增 synthetic.py、test_pair_geometry.py、test_flow.py、test_worker_flow.py；更新现有 test_candidates / test_session_fallback / test_decide / test_footprint / test_math / test_resume / test_state / test_watcher / test_server / test_kml 中编码旧行为的断言 | 新增 18 项全部通过；旧断言按新行为修改，不得放松新测试阈值 |
| output/README.md、docs/BENCHMARK.md | 文档 | 说明新参数、新状态、新建 session 的要求、接缝指标 |

## ② 原逻辑的问题分析与修改目标

RC1（直接原因）realtime/osfm_session.py::Session.ingest，原第 193–197 行：
```python
        if self.ground_alt is None:
            relative = d.get("relative_altitude")
            altitude = g["altitude"] - (relative if relative is not None else 30.0)
            self.ground_alt = float(self.reference.to_topocentric(g["latitude"], g["longitude"], altitude)[2])
            self.ground_src = "absolute_minus_relative" if relative is not None else "gps_minus_30_assumed"
```
没有相对高度时把“首张 GPS 高度 − 30 m”当地面 = 假设航高 30 m；实际约 126 m，足迹只有实际的 1/4.75。（这条兜底来自上一版 Prompt 里含糊的“GPSAltitude−30 并告警”描述。）

RC2 Session.orient 已算出相对定向（177 个内点），但只保存 `rels.append(Rel(ref, len(matches), len(inliers), method, R, t, diagnostic))`，内点下标丢失、从不三角化；pose.py::decide 的 relative_chain 分支（原第 165–166 行）
```python
        R = _rel_rotation(r) @ corrected[r.ref].R
        C = prior.C + corrected[r.ref].C - priors[r.ref].C
```
只传递旋转、继承参考帧的位置改正，尺度从不反馈。

RC3 pose.py::select_candidates（原第 108 行）
```python
        if 1.0 - baseline / max(current.Gs, 1e-6) < cfg.min_overlap:
            continue
```
current.Gs 是按假设航高算的短边足迹且各向同性，min_overlap=0.5：除时间最近一帧外全被排除；即使尺度正确，44% 航向重叠也过不了 0.5；旁向相邻航带还被拿短边判断。

RC4 两张图的窗口永远重建不起来：OpenSfM incremental_reconstruction 选起始像对时，_pair_reconstructability_arguments 用阈值 4×five_point_algo_threshold（默认 0.004 → 0.016），pairwise_reconstructability 要求“不能被纯旋转模型解释的 track 比例”≥ 0.3，否则得分 0、该像对不作为起始对。按本相机（tan 半视场 0.45×0.30，B/H = 0.333）模拟：正下视时该比例 0.00，倾斜 7° 时 0.24；且航向重叠 44% < 50%，沿航带没有三视 track。sfm_window 对这台相机和这种重叠度结构性不可用，状态永远是 relative_chain。另外 OpenSfM main 分支 two_view_reconstruction_plane_based 用 np.argmax(map(len, motion_inliers)) 选单应分解的解，在 Python 3 下对 map 对象取 argmax 恒为 0，等于总取第一个分解解——这正是平地上要额外评估单应候选的原因之一（以本机 OpenSfM 源码为准核对）。

RC5 没有姿态元数据 → 先验 = 正下视 + 航迹方向（首张 yaw = 0；航带首帧的“航迹方向”其实是跨航带位移）；pose_ok 又用这个猜测去卡改正量（yaw 20°、倾斜 10°）。

RC6 只有 rev 0 / rev 1（`record.update(status=status, rev=1, ...)`，只回收 _r0.png）：尺度确定前发布的贴图永不重投影；恢复 session 沿用假设的地面高程。

RC7 没有任何几何验收指标（接缝误差），错误没被自动发现。

修改目标：
- 不依赖任何人工填写的高度、也不依赖姿态元数据，仅用“相对定向 + 两张图的 GPS 位置”得到尺度、地面高程和绝对姿态；位置始终保持 GPS。
- 尺度未知时不贴图（状态 waiting_scale）；地面或姿态估计变化时重贴（rev 单调递增）。
- 每对计算接缝误差（seam.median_m / p90_m），作为验收指标。
- 保留 DJI/OPK（有姿态、有相对高度）的原有行为。

非目标：DEM / 起伏地形建模（单一水平地面模型）；Cesium World Terrain；相机标定（可选改进，见边界条件 6）；GPS-快门时间同步校正。

## ③ 详细的修改步骤与边界条件

### 第 0 步：读代码、跑现有测试、处理参考实现目录
1. 通读 realtime\ 下全部 .py、output\viewer.html、tools\replay.py、现有测试；找到本仓库运行测试的命令（README / BENCHMARK / 测试文件头），先跑一遍并记录基线结果。
2. 检查 D:\opendronemap\cesium\realtime_fix_reference\ 是否存在：
   - 存在：以其中文件为准。先在该目录运行 `python -m unittest discover -s realtime/tests -t .`，应输出 `Ran 18 tests ... OK`（只需 numpy + opencv-python）。然后：新增文件（pair_geometry.py、ground_model.py、tests/synthetic.py、test_pair_geometry.py、test_flow.py、test_worker_flow.py）原样复制；四个修改文件（pose.py、config.py、osfm_session.py、live_mosaic.py）与本机当前版本对比合并——PATCH.diff 是相对用户 11 月 13 日上传版本的 unified diff（pose +160/−32、config +21/−1、osfm_session +106/−22、live_mosaic +232/−41）；若本机在 11 月 13 日之后又有改动，保留本机改动再套用 PATCH.diff 的变化。不要拷贝空的 __init__.py。
   - 不存在：按本 Prompt 第④部分的代码实现。
3. 先列出你的实施计划（文件 × 步骤），再开始改；每完成一步跑一次相关测试，小步提交（如使用 git，每步一个 commit）。

### 第 1 步：realtime/pair_geometry.py（新增）
按 ④-7.1 逐字创建。自检：`python -c "import realtime.pair_geometry"`；跑 test_pair_geometry.py（6 项）。

### 第 2 步：realtime/ground_model.py（新增）
按 ④-7.2 逐字创建。自检：导入；from_json 对 gps_minus_30_assumed 返回 unknown。

### 第 3 步：realtime/config.py
按 ④-7.3 修改 min_overlap 默认值并追加字段；现有字段保持不变。自检：asdict(Config()) 可 JSON 序列化。

### 第 4 步：realtime/pose.py
按 ④-7.4 (a)–(e)。pose_ok、pose_delta、_rel_rotation、update_bias 不变。确认 _rel_rotation 只用于 5_point / plane_based / rotation_only（homography 方法的 rel.R 会被替换成 3×3 矩阵）。自检：现有 test_decide / test_candidates 中编码旧行为的断言（期望 min_overlap=0.5 的筛选结果、期望无姿态先验被 pose_ok 拒绝）按新行为改写；test_flow.py 3 项通过。

### 第 5 步：realtime/osfm_session.py
按 ④-7.5 (a)–(f)。注意：p1/p2 必须是传给 two_view_reconstruction_general 的同一组坐标（OpenSfM 归一化图像坐标），cam.pixel_bearing_many 才正确。自检：全工程 `findstr /s /n "gps_minus_30_assumed" *.py` 只剩恢复检查与 from_json 注释，不再有赋值。

### 第 6 步：realtime/live_mosaic.py
按 ④-7.6 (a)–(h)。FootprintError 从本机 footprint.py 导入（以本机名称为准）。自检：test_worker_flow.py 9 项通过。

### 第 7 步：state.py / report.py / output/viewer.html / tools/replay.py（未见文件，核对并适配）
- footprint.py::footprint_enu：确认只用传入的 ground_alt。
- state.py：记录可以没有 png、rev 可以 > 1；新增字段可序列化；发布内容必须是合法 JSON（无 numpy 类型、inf、NaN；可用 json.dumps(..., allow_nan=False) 自检）。
- report.py：新状态计入统计；输出接缝中位数 / p90 和地面估计。
- viewer.html：无 png 不建图层；同一 id rev 增大时替换图层而不是新增；新状态（waiting_scale、pair_aligned、pair_aligned_ref、pair_similarity、pair_similarity_ref、prior_bias、prior_backlog）的图例颜色；状态栏显示地面高程 / 航高 / 接缝；图层上限 60 与 reproject_last_n 一致。
- tools/replay.py：透传 --assumed-agl，结束时打印统计。
自检：`node tools\check_viewer.cjs` 无错误。

### 第 8 步：测试
新增 18 项（test_pair_geometry 6 + test_flow 3 + test_worker_flow 9）全部通过；原有测试更新后全部通过。test_pair_geometry.py 里 `from realtime.tests.synthetic import Flight` 按本机测试目录调整 import 路径，不改测试逻辑和阈值。

### 第 9 步：真实数据验证
新建 session（不要 --resume 旧 session），不给 --ground-alt / --assumed-agl，用用户现有回放方式（tools\replay.py，参数以本机为准）把 D:\yancheng_compressed\wz_flight2 每秒送一张；结束后收集 work\<session>\session.json、state 记录、report 输出。

### 边界条件（全部必须覆盖）
1. 第一张图 / 尚无可用像对：状态 waiting_scale，不出 PNG，记录照常发布；viewer 对没有 png 的记录不建图层。绝不凭空假设高度。
2. 基线太短（起飞、悬停、转弯）：< 5 m 或 √2·σ/B > 0.08 → 不用于定尺度，回退 relative_chain / rotation_only。
3. 航向重叠 < 50%：只有相邻帧重叠；不能跳帧（积压降级只匹配前一帧）。
4. 平地二义性：two-view 解不可用时用单应候选；都不行 → 二维相似回退 → 再不行按旧链条。
5. 坡地：地面法线与 GPS 高差不一致时不用地面整平（改用正下视假设）；单一水平面模型在起伏地形上有固有误差（非目标：DEM）。
6. 镜头畸变未标定：三角化的航高有偏，所以地面用“接缝闭合高度”；可选改进是相机标定（OpenSfM camera_models_overrides.json / ODM --cameras cameras.json），本次不做。
7. 固定来源：--ground-alt、DJI 相对高度永不被覆盖，但像对估计仍在后台统计（ground_pairs、ground_spread_m），便于发现填错。
8. --assumed-agl：临时值，第一个像对估计出来后被替换，已画的贴图自动重贴。与 --ground-alt 互斥。
9. 恢复 session：session.json 持久化 ground_model；旧 session（gps_minus_30_assumed）拒绝恢复并提示新建。
10. 积压：lag > max_lag_s 时只匹配前一帧；lag > 3×max_lag_s 且尺度已稳定时才完全跳过匹配；尺度未稳定前每帧都要定向。
11. 重投影限流：每个循环最多 3 张；地面未稳定期间只重画最近 60 张；强制队列不限年龄；旧 PNG 30 秒后回收；rev 单调递增。
12. EXIF：GPSAltitudeRef 为空、GPSImgDirection 为 NaN、无 XMP 都要能正常入库（已做的兼容保留）。
13. 相机安装方向未知（图像上方可能朝前、朝后或朝侧；可能在三轴云台上，也可能硬连接）：不得用先验航向卡像对解；_gate 对无姿态相机只检查倾斜 ≤ 25°。
14. DJI / 有 OPK 的数据：行为保持（pose_ok 仍然生效；有相对高度时地面固定）。
15. 发布到 state 的内容必须是合法 JSON（不能有 numpy 类型、inf、NaN）。
16. 未见文件按第 7 步核对适配；现有测试里编码旧行为的断言（期望 gps_minus_30_assumed、期望 min_overlap=0.5 的筛选结果、期望无姿态先验被 pose_ok 拒绝）按新行为改，但不得放松新测试的阈值。

已知限制（非目标）：单一水平地面模型（建筑、树木有投影差）；GPS 与快门的时间同步误差会表现为沿航向的固定偏移；严重积压时航带首帧可能保持猜测航向；Cesium World Terrain / DEM 不在本次范围。

### 验收标准（真实数据，新建 session，D:\yancheng_compressed\wz_flight2，每秒一张）
- 全工程搜不到仍在生效的 gps_minus_30_assumed 赋值；session.json 的 ground_src == "sfm_seam"。
- X_006_00048 / X_006_00049 的 agl_m 在 126 ± 8 m 内，ground_alt_enu 约 12–13 ± 8 m；两张贴图沿航向重叠约 40–50%，足迹约 114 × 76 m。
- ≥ 80% 的帧状态为 pair_aligned / pair_aligned_ref；这些帧的 seam.median_m 中位数 ≤ 1.5 m、p90 ≤ 3 m。这是目标值：达不到时不要调松门限凑数，而是把实测分布、每对的 rel[].geom 和 msg 报告出来。
- 新增 18 项测试全部通过；原有测试更新后全部通过；tools/check_viewer.cjs 无错误。
- 报告每帧耗时（timing_ms）和 lag；若持续积压，建议调 feature_process_size。

### 最终回报内容
改了哪些文件 / 方法；测试结果（命令与输出）；真实数据上的地面高程 / 航高 / 状态分布 / 接缝统计（中位数、p90、最大值）；与本 Prompt 不一致之处及原因；未见文件的适配说明。

## ④ 修改后的代码伪代码或关键片段

### 7.1 新文件 realtime/pair_geometry.py（完整）
```python
"""Two-view georeferencing: scale, ground height and absolute attitude of an image pair from
relative orientation plus the two GPS positions (numpy + cv2 only, no OpenSfM import).

Conventions (identical to realtime/pose.py and OpenSfM):
  * camera frame: x right, y down, z forward;  world frame: ENU (x east, y north, z up)
  * R_wc: world -> camera rotation;  C: camera centre in ENU
  * relative pose from reconstruction.two_view_reconstruction_general(p_ref, p_new, ...):
        x_new = R_rel @ x_ref + t_rel          (t_rel has arbitrary scale)
"""
import numpy as np
import cv2


def unit(v):
    v = np.asarray(v, dtype=float)
    n = np.linalg.norm(v)
    if not np.isfinite(n) or n < 1e-12:
        raise ValueError("zero-length vector")
    return v / n


def triangulate_midpoint(b_ref, b_new, R_rel, t_rel):
    """Mid-point triangulation in the REF camera frame with the baseline normalised to 1.

    Returns X (N,3), ok (N,) bool, parallax (N,) rad, O (3,) = unit vector from ref centre to new centre."""
    R_rel = np.asarray(R_rel, dtype=float)
    O = unit(-R_rel.T @ np.asarray(t_rel, dtype=float).reshape(3))
    d1 = b_ref / np.linalg.norm(b_ref, axis=1, keepdims=True)
    d2 = (b_new / np.linalg.norm(b_new, axis=1, keepdims=True)) @ R_rel      # rows = R_rel.T @ b_new_i
    e = np.einsum("ij,ij->i", d1, d2)
    den = 1.0 - e * e
    p, q = d1 @ O, d2 @ O
    with np.errstate(divide="ignore", invalid="ignore"):
        a = (p - e * q) / den
        c = (e * p - q) / den
    X = 0.5 * (a[:, None] * d1 + O + c[:, None] * d2)
    ok = (den > 1e-8) & (a > 0) & (c > 0) & np.all(np.isfinite(X), axis=1)
    return X, ok, np.arccos(np.clip(e, -1.0, 1.0)), O


def fit_plane_ransac(X, tol, iters=300, seed=0):
    """Dominant plane n.X = d0 through points X. Returns n (unit), centroid m, inlier mask."""
    rng = np.random.default_rng(seed)
    n_pts = len(X)
    best = None
    for _ in range(iters):
        i = rng.choice(n_pts, 3, replace=False)
        n = np.cross(X[i[1]] - X[i[0]], X[i[2]] - X[i[0]])
        ln = np.linalg.norm(n)
        if ln < 1e-12:
            continue
        n /= ln
        inl = np.abs((X - X[i[0]]) @ n) < tol
        if best is None or inl.sum() > best.sum():
            best = inl
    if best is None or best.sum() < 3:
        raise ValueError("plane fit failed")
    for _ in range(2):                                   # least-squares refinement on the inliers
        m = X[best].mean(axis=0)
        n = np.linalg.svd(X[best] - m)[2][2]
        best = np.abs((X - m) @ n) < tol
        if best.sum() < 3:
            raise ValueError("plane fit failed")
    m = X[best].mean(axis=0)
    n = np.linalg.svd(X[best] - m)[2][2]
    return n, m, best


def homography_candidates(b_ref, b_new, thr=0.004):
    """Plane-induced relative poses (R_rel, t_rel) from OpenCV's homography decomposition. On flat ground the
    5-point answer can be the planar 'twin' or a rotation-dominated solution; these are the alternatives."""
    x1 = (b_ref[:, :2] / b_ref[:, 2:3]).astype(np.float64)
    x2 = (b_new[:, :2] / b_new[:, 2:3]).astype(np.float64)
    H, mask = cv2.findHomography(x1, x2, cv2.RANSAC, thr)
    if H is None:
        return []
    _, Rs, ts, ns = cv2.decomposeHomographyMat(H, np.eye(3))
    out = []
    for R, t in zip(Rs, ts):                              # up to 4; wrong ones fail the gates downstream
        t = np.asarray(t, dtype=float).ravel()
        if np.all(np.isfinite(t)) and np.linalg.norm(t) > 1e-9:
            out.append((np.asarray(R, dtype=float), t))
    return out


def _geometry_for(b_ref, b_new, R_rel, t_rel, C_ref, C_new, down_hint, cfg, up_ref_prior=None):
    X, ok, par, O = triangulate_midpoint(b_ref, b_new, R_rel, t_rel)
    res = dict(ok=False, reason="", n_tri=int(ok.sum()), tri_ratio=float(ok.mean()) if len(ok) else 0.0)
    if ok.sum() < cfg["min_tri_points"] or ok.mean() < cfg["min_tri_ratio"]:
        res["reason"] = "cheirality"
        return res
    X, par = X[ok], par[ok]
    res["parallax_deg"] = float(np.degrees(np.median(par)))
    if res["parallax_deg"] < cfg["min_parallax_deg"]:
        res["reason"] = "low_parallax"
        return res
    depth = np.median(np.linalg.norm(X, axis=1))
    try:
        n, m, inl = fit_plane_ransac(X, cfg["plane_tol_frac"] * depth)
    except ValueError:
        res["reason"] = "plane_fit"
        return res
    if n @ m > 0:                                         # orient: n points from the ground to the camera
        n = -n
    res["plane_inlier_ratio"] = float(inl.mean())
    res["plane_tilt_deg"] = float(np.degrees(np.arccos(np.clip(-n @ down_hint, -1, 1))))

    g = np.asarray(C_new, dtype=float) - np.asarray(C_ref, dtype=float)
    B_h = float(np.hypot(g[0], g[1]))
    res["baseline_m"] = B_h
    res["scale_sigma"] = float(np.sqrt(2.0) * cfg["gps_rel_accuracy_m"] / max(B_h, 1e-9))

    # --- choose the "up" direction in the ref camera frame --------------------------------------
    plane_ok = (res["plane_inlier_ratio"] >= cfg["min_plane_inlier_ratio"]
                and res["plane_tilt_deg"] <= cfg["max_plane_tilt_deg"])
    if up_ref_prior is not None:                          # real attitude metadata (OPK): trust it
        up, up_src = unit(up_ref_prior), "opk"
    elif plane_ok:
        up, up_src = n, "ground_plane"
    else:                                                 # nadir assumption: mean optical axis reversed
        up, up_src = unit(-(np.array([0, 0, 1.0]) + R_rel.T @ np.array([0, 0, 1.0]))), "nadir_assumed"
    b_v = float(O @ up)
    b_h = O - b_v * up
    lb = float(np.linalg.norm(b_h))
    res["baseline_horizontal_frac"] = lb
    if lb < cfg["min_baseline_horizontal_frac"]:
        res["reason"] = "baseline_not_horizontal"       # typical for the planar 'twin' solution
        return res
    s = B_h / lb                                          # metres per model unit
    if up_src == "ground_plane" and abs(s * b_v - g[2]) > max(cfg["dz_tol_m"], cfg["dz_tol_frac"] * B_h):
        # sloping ground or biased solution: do not use the plane to level the cameras
        up, up_src = unit(-(np.array([0, 0, 1.0]) + R_rel.T @ np.array([0, 0, 1.0]))), "nadir_assumed"
        b_v = float(O @ up); b_h = O - b_v * up; lb = float(np.linalg.norm(b_h))
        if lb < cfg["min_baseline_horizontal_frac"]:
            res["reason"] = "baseline_not_horizontal"
            return res
        s = B_h / lb

    # --- heights above the dominant plane, measured along 'up' ----------------------------------
    h_ref = -float(np.median(X[inl] @ up))                # ground is below the camera: up.X < 0
    h_new = h_ref + b_v
    agl_ref, agl_new = s * h_ref, s * h_new
    if not (cfg["min_agl_m"] <= agl_ref <= cfg["max_agl_m"] and cfg["min_agl_m"] <= agl_new <= cfg["max_agl_m"]):
        res["reason"] = "agl_range"
        return res

    # --- absolute attitude: world up -> up, horizontal GPS baseline -> horizontal model baseline ----
    e1 = np.array([g[0], g[1], 0.0]) / B_h
    e3 = np.array([0.0, 0.0, 1.0])
    e2 = np.cross(e3, e1)
    c1 = b_h / lb
    c3 = up
    c2 = np.cross(c3, c1)
    R_wc_ref = np.outer(c1, e1) + np.outer(c2, e2) + np.outer(c3, e3)
    R_wc_new = R_rel @ R_wc_ref
    res.update(ok=True, up_src=up_src, scale_m_per_unit=float(s), agl_ref=float(agl_ref), agl_new=float(agl_new),
               ground_alt=float(0.5 * ((C_ref[2] - agl_ref) + (C_new[2] - agl_new))),
               dz_model=float(s * b_v), dz_gps=float(g[2]),
               R_wc_ref=R_wc_ref, R_wc_new=R_wc_new,
               tilt_ref_deg=float(np.degrees(np.arccos(np.clip(-R_wc_ref[2] @ e3, -1, 1)))),
               tilt_new_deg=float(np.degrees(np.arccos(np.clip(-R_wc_new[2] @ e3, -1, 1)))))
    return res


DEFAULTS = dict(min_tri_points=20, min_tri_ratio=0.7, min_parallax_deg=2.0, plane_tol_frac=0.015,
                min_plane_inlier_ratio=0.5, max_plane_tilt_deg=35.0, min_pair_baseline_m=5.0,
                gps_rel_accuracy_m=0.5, max_pair_scale_sigma=0.08, min_baseline_horizontal_frac=0.8,
                dz_tol_m=3.0, dz_tol_frac=0.15, min_agl_m=5.0, max_agl_m=3000.0,
                max_rel_tilt_dev_deg=20.0, prefer_two_view_margin_deg=3.0, similarity_thr=0.004, min_similarity_inlier_ratio=0.5)


def estimate_pair_geometry(b_ref, b_new, R_rel, t_rel, C_ref, C_new, cfg=None, up_ref_prior=None,
                           R_rel_expected=None):
    """Scale, ground height and absolute attitude of an image pair from relative orientation + 2 GPS fixes.

    b_ref, b_new   : (N,3) bearings of the relative-orientation INLIERS (camera.pixel_bearing_many)
    R_rel, t_rel   : x_new = R_rel @ x_ref + t_rel (3x3 matrix or rotation vector, 3-vector of arbitrary scale);
                     may be None -> only the plane-induced candidates are tried
    C_ref, C_new   : GPS camera centres in the session ENU frame (metres)
    up_ref_prior   : world 'up' in the ref camera frame when real attitude metadata exists
                     (R_wc_prior_ref @ [0,0,1]); None for cameras without attitude
    R_rel_expected : expected relative rotation R_wc_prior_new @ R_wc_prior_ref.T (priors, ideally corrected by
                     the learned mount offset); None -> identity. Only its effect on the optical axis is used,
                     so a wrong prior heading does no harm, and opposite flight strips are handled.

    On a flat scene relative orientation is ambiguous (planar twin / rotation-dominated answers), so every
    candidate is evaluated and the admissible one closest to R_rel_expected wins.
    """
    cfg = dict(DEFAULTS, **(cfg or {}))
    C_ref, C_new = np.asarray(C_ref, dtype=float), np.asarray(C_new, dtype=float)
    down_hint = unit(-np.asarray(up_ref_prior, dtype=float)) if up_ref_prior is not None else np.array([0.0, 0.0, 1.0])
    R_exp = np.eye(3) if R_rel_expected is None else np.asarray(R_rel_expected, dtype=float)
    B_h = float(np.hypot(*(C_new[:2] - C_ref[:2])))
    if not np.isfinite(B_h) or B_h < cfg["min_pair_baseline_m"]:
        return dict(ok=False, reason="short_baseline", baseline_m=B_h)
    if np.sqrt(2.0) * cfg["gps_rel_accuracy_m"] / B_h > cfg["max_pair_scale_sigma"]:
        return dict(ok=False, reason="scale_uncertain", baseline_m=B_h)
    best, reasons = None, []

    def consider(solver, Rc, tc):
        nonlocal best
        try:
            cand = _geometry_for(b_ref, b_new, Rc, tc, C_ref, C_new, down_hint, cfg, up_ref_prior)
        except ValueError as exc:
            cand = dict(ok=False, reason="degenerate:" + str(exc))
        cand["solver"] = solver
        cand["R_rel"] = Rc
        dR = Rc @ R_exp.T
        cand["rel_rot_dev_deg"] = float(np.degrees(np.arccos(np.clip((np.trace(dR) - 1) / 2, -1, 1))))
        # optical-axis change between the two shots, compared with the expectation
        cand["rel_tilt_dev_deg"] = float(np.degrees(np.arccos(np.clip(
            (Rc.T @ [0, 0, 1.0]) @ (R_exp.T @ [0, 0, 1.0]), -1, 1))))
        if cand["ok"] and cand["rel_tilt_dev_deg"] > cfg["max_rel_tilt_dev_deg"]:
            cand["ok"], cand["reason"] = False, "rel_tilt"
        if not cand["ok"]:
            reasons.append(solver + ":" + cand["reason"])
        elif best is None:
            best = cand
        elif best["solver"] == "two_view":                 # keep ODM's own answer unless clearly less plausible
            if cand["rel_tilt_dev_deg"] + cfg["prefer_two_view_margin_deg"] < best["rel_tilt_dev_deg"]:
                best = cand
        elif cand["rel_tilt_dev_deg"] < best["rel_tilt_dev_deg"]:
            best = cand

    if R_rel is not None and t_rel is not None:
        R0 = np.asarray(R_rel, dtype=float)
        if R0.shape != (3, 3):
            R0 = cv2.Rodrigues(R0.reshape(3))[0]
        consider("two_view", R0, np.asarray(t_rel, dtype=float).reshape(3))
    # The plane-induced alternatives are only needed when ODM's answer is missing, inadmissible or implausible.
    if best is None or best["rel_tilt_dev_deg"] > cfg["prefer_two_view_margin_deg"]:
        try:
            alternatives = homography_candidates(b_ref, b_new, cfg["similarity_thr"])
        except cv2.error:
            alternatives = []
        for R2, t2 in alternatives:
            consider("homography", R2, t2)
    if best is None:
        return dict(ok=False, reason=";".join(reasons) or "no_candidate")
    best["rejected"] = reasons
    return best


def similarity_geometry(b_ref, b_new, C_ref, C_new, cfg=None):
    """Nadir / flat-ground fallback that needs no 3-D solution.

    For two near-nadir shots the image-to-image map is a 2-D similarity  x_ref = a * Rot(phi) * x_new + p
    (x = bearing x/z, y/z; y points DOWN).  Then
        AGL_ref = B / |p|,   AGL_new = a * AGL_ref,
        yaw_ref = azimuth(GPS baseline) - atan2(p_x, -p_y),   yaw_new = yaw_ref + phi
    where yaw is the azimuth of the image-up direction (same convention as pose.ypr_from_R_wc).
    """
    cfg = dict(DEFAULTS, **(cfg or {}))
    C_ref, C_new = np.asarray(C_ref, dtype=float), np.asarray(C_new, dtype=float)
    g = C_new - C_ref
    B_h = float(np.hypot(g[0], g[1]))
    res = dict(ok=False, reason="", baseline_m=B_h, solver="similarity")
    if B_h < cfg["min_pair_baseline_m"]:
        res["reason"] = "short_baseline"
        return res
    res["scale_sigma"] = float(np.sqrt(2.0) * cfg["gps_rel_accuracy_m"] / B_h)
    if res["scale_sigma"] > cfg["max_pair_scale_sigma"]:
        res["reason"] = "scale_uncertain"
        return res
    x1 = (b_ref[:, :2] / b_ref[:, 2:3]).astype(np.float32)
    x2 = (b_new[:, :2] / b_new[:, 2:3]).astype(np.float32)
    A, inl = cv2.estimateAffinePartial2D(x2, x1, method=cv2.RANSAC, ransacReprojThreshold=cfg["similarity_thr"],
                                         maxIters=2000, confidence=0.999)
    if A is None or inl is None or int(inl.sum()) < cfg["min_tri_points"]:
        res["reason"] = "similarity_fit"
        return res
    res["inlier_ratio"] = float(inl.mean())
    if res["inlier_ratio"] < cfg["min_similarity_inlier_ratio"]:
        res["reason"] = "similarity_inliers"
        return res
    a = float(np.hypot(A[0, 0], A[1, 0]))
    phi = float(np.degrees(np.arctan2(A[1, 0], A[0, 0])))
    p = A[:, 2].astype(float)
    lp = float(np.hypot(p[0], p[1]))
    if lp < np.tan(np.radians(cfg["min_parallax_deg"])) or not (0.8 <= a <= 1.25):
        res["reason"] = "low_parallax" if lp < np.tan(np.radians(cfg["min_parallax_deg"])) else "scale_change"
        return res
    agl_ref = B_h / lp
    agl_new = a * agl_ref
    if not (cfg["min_agl_m"] <= agl_ref <= cfg["max_agl_m"] and cfg["min_agl_m"] <= agl_new <= cfg["max_agl_m"]):
        res["reason"] = "agl_range"
        return res
    yaw_ref = float(np.degrees(np.arctan2(g[0], g[1]) - np.arctan2(p[0], -p[1])))
    res.update(ok=True, up_src="nadir_assumed", agl_ref=float(agl_ref), agl_new=float(agl_new),
               yaw_ref=(yaw_ref + 180.0) % 360.0 - 180.0, yaw_new=(yaw_ref + phi + 180.0) % 360.0 - 180.0,
               ground_alt=float(0.5 * ((C_ref[2] - agl_ref) + (C_new[2] - agl_new))))
    return res


def ground_points(R_wc, C, ground_alt, bearings):
    """Intersect camera rays with the horizontal plane z = ground_alt. Returns (N,2) ENU and a validity mask."""
    d = bearings @ R_wc                                   # rows = R_wc.T @ b_i  (world directions)
    ok = d[:, 2] < -1e-6
    k = (C[2] - ground_alt) / -d[:, 2]
    return C[:2] + d[:, :2] * k[:, None], ok


def seam_error(R_ref, C_ref, R_new, C_new, ground_alt, b_ref, b_new):
    """Distance on the ground between the two projections of each matched point (metres)."""
    g1, ok1 = ground_points(R_ref, C_ref, ground_alt, b_ref)
    g2, ok2 = ground_points(R_new, C_new, ground_alt, b_new)
    ok = ok1 & ok2
    if ok.sum() == 0:
        return dict(n=0, median=float("inf"), p90=float("inf"))
    e = np.linalg.norm(g1[ok] - g2[ok], axis=1)
    return dict(n=int(ok.sum()), median=float(np.median(e)), p90=float(np.percentile(e, 90)))


def seam_closing_ground(R_ref, C_ref, R_new, C_new, b_ref, b_new):
    """Ground height (ENU U) for which the two tiles, rendered with EXACTLY these poses, agree along the
    baseline.  For every match  g_new(z) - g_ref(z) = a_k - z * c_k  is linear in the ground height z, so
    z_k = (a_k . e) / (c_k . e)  with e = unit horizontal baseline; the answer is the median over matches.
    Also returns the remaining across-track offset (metres) and the number of usable matches."""
    C_ref, C_new = np.asarray(C_ref, dtype=float), np.asarray(C_new, dtype=float)
    g = C_new[:2] - C_ref[:2]
    B = float(np.hypot(*g))
    if B < 1e-6:
        return None
    e = g / B
    d1 = b_ref @ R_ref
    d2 = b_new @ R_new
    ok = (d1[:, 2] < -1e-6) & (d2[:, 2] < -1e-6)
    D1 = d1[ok, :2] / -d1[ok, 2:3]
    D2 = d2[ok, :2] / -d2[ok, 2:3]
    a = g + C_new[2] * D2 - C_ref[2] * D1
    c = D2 - D1
    den = c @ e
    use = np.abs(den) > 1e-3
    if use.sum() < 8:
        return None
    z = float(np.median((a[use] @ e) / den[use]))
    perp = np.array([-e[1], e[0]])
    resid = a[use] - z * c[use]
    return dict(ground_alt=z, across_m=float(np.median(resid @ perp)), along_m=float(np.median(resid @ e)),
                n=int(use.sum()), spread_m=float(1.4826 * np.median(np.abs((a[use] @ e) / den[use] - z))))
```

### 7.2 新文件 realtime/ground_model.py（完整）
```python
"""Ground elevation used for the planar mosaic."""
from collections import deque

import numpy as np


class GroundModel:
    """Ground height on the session ENU 'U' axis. The OpenSfM reference altitude is 0, so U ~= GPS altitude.

    Sources, strongest first:
      argument_enu             --ground-alt given by the operator (never overwritten)
      absolute_minus_relative  DJI AbsoluteAltitude - RelativeAltitude of the first image (never overwritten)
      sfm_seam                 running median of per-pair seam-closing estimates
      assumed_agl              --assumed-agl (provisional, replaced by the first sfm_seam estimate)
      None                     unknown: nothing may be rendered or excluded on the basis of a footprint
    """
    FIXED = ("argument_enu", "absolute_minus_relative")

    def __init__(self, window=25, tol_m=0.5, tol_frac=0.01, stable_pairs=5):
        self.value, self.src = None, None
        self.samples = deque(maxlen=window)
        self.tol_m, self.tol_frac, self.stable_pairs = tol_m, tol_frac, stable_pairs

    known = property(lambda self: self.value is not None)
    fixed = property(lambda self: self.src in self.FIXED)
    reliable = property(lambda self: self.fixed or (self.src == "sfm_seam" and len(self.samples) >= self.stable_pairs))

    def set_fixed(self, value, src):
        assert src in self.FIXED
        self.value, self.src = float(value), src

    def set_assumed(self, value):
        if self.value is None:
            self.value, self.src = float(value), "assumed_agl"

    def observe(self, z):
        """Feed one seam-closing estimate; the value is the running median unless a fixed source is set."""
        if z is None or not np.isfinite(z):
            return
        self.samples.append(float(z))
        if not self.fixed:
            self.value, self.src = float(np.median(self.samples)), "sfm_seam"

    def stale(self, ground_used, agl):
        """True when a tile rendered with `ground_used` should be re-projected."""
        if self.value is None:
            return False
        if ground_used is None:
            return True
        return abs(self.value - ground_used) > max(self.tol_m, self.tol_frac * abs(agl))

    def spread(self):
        if len(self.samples) < 2:
            return None
        s = np.asarray(self.samples)
        return float(1.4826 * np.median(np.abs(s - np.median(s))))

    def to_json(self):
        return dict(value=self.value, src=self.src, samples=list(self.samples))

    @classmethod
    def from_json(cls, d, **kw):
        g = cls(**kw)
        if d and d.get("src") in cls.FIXED + ("sfm_seam",) and d.get("value") is not None:
            g.value, g.src = float(d["value"]), d["src"]
            g.samples.extend(float(v) for v in d.get("samples", []))
        return g                                          # anything else (e.g. old 'gps_minus_30_assumed') => unknown
```

### 7.3 realtime/config.py::Config
把 min_overlap 默认值由 0.5 改为 0.2（含义改为两张足迹的面积重叠率），并追加字段：
```python
    min_overlap: float = 0.2          # AREA overlap of the two footprints (was 0.5 of the short side)
    # --- scale / ground height -----------------------------------------------------------------
    assumed_agl_m: float = 0.0        # optional planned flight height; 0 = make no assumption
    ground_window: int = 25           # running median over this many pair estimates
    ground_stable_pairs: int = 5      # pairs before the estimate counts as settled
    reproject_tol_m: float = 0.5      # re-render a tile when the ground moved by more than
    reproject_tol_frac: float = 0.01  # max(reproject_tol_m, reproject_tol_frac * AGL)
    reproject_last_n: int = 60        # only the newest unsettled tiles are re-rendered when the ground moves
    max_reproject_per_cycle: int = 3
    # --- pair geometry (relative orientation + two GPS fixes) ----------------------------------
    gps_rel_accuracy_m: float = 0.5   # frame-to-frame GPS noise, not the absolute accuracy
    min_pair_baseline_m: float = 5.0
    max_pair_scale_sigma: float = 0.08
    min_parallax_deg: float = 2.0
    max_abs_tilt_deg: float = 25.0
    max_agl_m: float = 3000.0
    unknown_scale_max_dist_m: float = 400.0
    # --- window reconstruction / backlog -------------------------------------------------------
    backlog_skip_factor: float = 3.0  # lag > factor * max_lag_s: no matching at all; in between: previous frame only
    window_min_shots: int = 3
    window_without_attitude: bool = False
```
（现有字段保持不变：pattern、poll_interval_s、stable_polls、write_timeout_s、gps_accuracy_m=3.0、feature_type="AKAZE"、feature_process_size=1600、feature_min_frames=4000、k_candidates=5、window_size=6、bh_min/target/max=0.2/0.3/0.5、bh_min_rel=0.12、strip_gap_s=20、search_last_n=300、min_rel_inliers=30、max_dyaw_deg=20、max_tilt_deg=10、bias_max_age_s=30、min_agl_m=5、min_ray_depression_deg=10、max_range_factor=6、overlay_max_side=1536、backlog_policy="latest"、max_lag_s=5、publish_prior_first、port=8080。）

### 7.4 realtime/pose.py 的修改
(a) 文件顶部新增
```python
from .pair_geometry import seam_closing_ground, seam_error

PRIOR_LIKE = ("waiting_scale", "prior", "prior_bias", "prior_backlog")
GEOREFERENCED = ("sfm_window", "pair_aligned", "pair_similarity")


def is_georeferenced(status):
    """True when the attitude comes from image geometry + GPS, not from a guess or a chain of guesses."""
    return isinstance(status, str) and (status in GEOREFERENCED or status.endswith("_ref"))
```
(b) Rel 数据类追加三个带默认值的字段（放在 angle_deg 之后）：
```python
    geom: object = None      # pair_geometry result (dict) or None; never serialised
    b_ref: object = None     # inlier bearings in the reference / new image, (N, 3)
    b_new: object = None
```
(c) prior_pose 的返回改为 `return C, R, (float(C[2] - ground_alt) if ground_alt is not None else 0.0), source`
(d) 新增 overlap_fraction，重写 select_candidates：
```python
def overlap_fraction(delta_en, yaw_deg, gx, gy):
    """Area overlap of two equal footprints whose centres differ by delta_en (east, north).

    gx / gy are the ground sizes along the image x (width) / y (height) axes and yaw is the
    azimuth of the image-up axis, so forward and side overlap use the correct side of the frame.
    """
    y = np.radians(yaw_deg)
    up = np.array([np.sin(y), np.cos(y)])
    right = np.array([np.cos(y), -np.sin(y)])
    ox = max(0.0, 1.0 - abs(float(delta_en @ right)) / max(gx, 1e-6))
    oy = max(0.0, 1.0 - abs(float(delta_en @ up)) / max(gy, 1e-6))
    return ox * oy


def select_candidates(new, done, poses, cfg, footprint=None, yaw_deg=None):
    """Keep the nearest capture time, then frames that really overlap.

    footprint = (agl, gx, gy) in metres for the CURRENT ground estimate, or None while the scale is
    unknown. With an unknown scale nothing is excluded on the basis of a guessed footprint: the
    nearest frames are matched and the matcher decides. yaw_deg is the image-up azimuth when it is
    trustworthy (aligned neighbour or attitude metadata), else None.
    """
    current = poses[new]
    eligible = [im for im in done[-cfg.search_last_n:] if im != new and im in poses]
    if not eligible or cfg.k_candidates <= 0:
        return []
    # Arrival order need not equal capture order. Ties favor the latest arrival.
    previous = min(reversed(eligible), key=lambda im: abs(poses[im].capture_time - current.capture_time))
    out, scored = [previous], []
    for im in reversed(eligible):
        if im == previous:
            continue
        delta = poses[im].C[:2] - current.C[:2]
        baseline = float(np.linalg.norm(delta))
        if footprint is None:
            if baseline <= cfg.unknown_scale_max_dist_m:
                scored.append(((1, baseline), im))
            continue
        agl, gx, gy = footprint
        if yaw_deg is None:
            overlap = max(0.0, 1.0 - baseline / max(gx, gy, 1e-6))
        else:
            overlap = overlap_fraction(delta, yaw_deg, gx, gy)
        if overlap < cfg.min_overlap:
            continue
        ratio = baseline / max(agl, 1e-6)
        scored.append(((0 if cfg.bh_min <= ratio <= cfg.bh_max else 1, abs(ratio - cfg.bh_target)), im))
    for _, im in sorted(scored, key=lambda item: item[0]):
        if len(out) >= cfg.k_candidates:
            break
        out.append(im)
    return out
```
(e) pose_ok、pose_delta、_rel_rotation、update_bias 不变。新增门限函数，并把 decide 换成 decide_ex + 兼容包装：
```python
def absolute_pose_ok(C, R, cfg):
    """Gate for a pose that does not lean on the prior attitude: valid rotation, near-nadir."""
    C, R = np.asarray(C), np.asarray(R)
    if C.shape != (3,) or R.shape != (3, 3) or not np.all(np.isfinite(C)) or not np.all(np.isfinite(R)):
        return False
    if not np.allclose(R @ R.T, np.eye(3), atol=1e-5) or not np.isclose(np.linalg.det(R), 1, atol=1e-5):
        return False
    return angle(R[2], [0.0, 0.0, -1.0]) <= cfg.max_abs_tilt_deg


def _gate(prior, C, R, cfg):
    # With real attitude metadata the prior is evidence, so keep the conservative comparison.
    # Without it the prior heading/tilt is only "nadir + track direction": comparing against that
    # guess would reject correct solutions (crab angle, hard-mounted tilted camera, first frame).
    return pose_ok(prior, C, R, cfg) if prior.src == "opk" else absolute_pose_ok(C, R, cfg)


def decide_ex(prior, win, rel, bias, corrected, cfg, priors=None, now=None):
    """sfm_window -> pair_aligned -> pair_similarity -> relative_chain -> rotation_only -> prior_bias -> prior.

    Returns (status, C, R, used_rel). used_rel is the Rel whose matches justify the pose (None for
    prior-like results); the caller uses its inlier bearings for the seam-closing ground estimate.
    """
    now = time.time() if now is None else now
    with_bearings = sorted((r for r in rel if r.b_ref is not None and r.method in ("5_point", "plane_based", "homography")),
                           key=lambda r: r.n_inl, reverse=True)
    if win and _gate(prior, win["C"], win["R_wc"], cfg):
        return "sfm_window", np.asarray(win["C"]), np.asarray(win["R_wc"]), (with_bearings[0] if with_bearings else None)
    # Georeferenced pair: attitude from relative orientation + the two GPS fixes; the position stays on
    # GPS. Prefer the admissible pair closest in capture time: every image is then oriented in the same
    # role (as the NEW image of the pair with its predecessor), so a systematic bias of the relative
    # orientation (e.g. un-modelled lens distortion) cancels between neighbouring tiles.
    priors = {} if priors is None else priors
    def _time_gap(r):
        return abs(priors[r.ref].capture_time - prior.capture_time) if r.ref in priors else float("inf")
    geoms = sorted((r for r in rel if isinstance(r.geom, dict) and r.geom.get("ok")),
                   key=lambda r: (_time_gap(r), -r.n_inl))
    for r in geoms:
        if r.geom.get("solver") == "similarity":
            status, R = "pair_similarity", R_wc_from_ypr(r.geom["yaw_new"], -90.0, 0.0)
        else:
            status, R = "pair_aligned", np.asarray(r.geom["R_wc_new"], dtype=float)
        C = prior.C.copy()
        if _gate(prior, C, R, cfg):
            return status, C, R, r
    usable = sorted((r for r in rel if r.R is not None and r.n_inl >= cfg.min_rel_inliers
                     and r.n_inl / max(r.n_matches, 1) >= getattr(cfg, "min_rel_inlier_ratio", 0.2)),
                    key=lambda r: (r.n_inl, r.n_inl / max(r.n_matches, 1)), reverse=True)
    for r in usable:
        if r.method not in ("5_point", "plane_based") or r.ref not in corrected or r.ref not in priors:
            continue
        R = _rel_rotation(r) @ corrected[r.ref].R
        C = prior.C + corrected[r.ref].C - priors[r.ref].C
        if _gate(prior, C, R, cfg):
            return "relative_chain", C, R, r
    for r in usable:
        if r.method != "rotation_only" or r.ref not in corrected:
            continue
        R = _rel_rotation(r) @ corrected[r.ref].R
        if _gate(prior, prior.C, R, cfg):
            return "rotation_only", prior.C.copy(), R, None
    if bias and 0 <= now - bias.updated_at <= cfg.bias_max_age_s:
        C, R = prior.C + bias.dC, bias.dR @ prior.R
        if _gate(prior, C, R, cfg):
            return "prior_bias", C, R, None
    return "prior", prior.C.copy(), prior.R.copy(), None


def decide(prior, win, rel, bias, corrected, cfg, priors=None, now=None):
    """Backward-compatible wrapper: (status, C, R)."""
    return decide_ex(prior, win, rel, bias, corrected, cfg, priors=priors, now=now)[:3]


def _pair_ref_rotation(geom):
    if geom.get("solver") == "similarity":
        return R_wc_from_ypr(geom["yaw_ref"], -90.0, 0.0)
    return np.asarray(geom["R_wc_ref"], dtype=float)


def settle_pair(status, C, R, used, rels, corrected, priors, statuses, ground, cfg):
    """Bookkeeping after decide_ex() for a georeferenced result. Pure (no I/O), so it is unit-tested.

    1. Every matched reference that is not georeferenced yet (still on its prior, or chained from
       one) takes the attitude its own pair implies for it. This is how the first image of a
       flight / of a strip gets a heading and a tilt.
    2. The ground model is fed, for every georeferenced reference, with the height that closes the
       seam between the two poses that are actually going to be rendered.
    3. The seam error against the reference that justified the pose is measured (QA).
    `statuses` maps image name -> last published status. Mutates `corrected` and `ground`.
    Returns dict(realigned={name: new_status}, ground_pairs=[dict], seam=dict|None).
    """
    out = dict(realigned={}, ground_pairs=[], seam=None)
    if status not in GEOREFERENCED:
        return out
    C, R = np.asarray(C, dtype=float), np.asarray(R, dtype=float)
    pairs = [r for r in rels if r.b_ref is not None and r.ref in corrected and isinstance(r.geom, dict) and r.geom.get("ok")]
    for r in pairs:
        if is_georeferenced(statuses.get(r.ref)) or r.ref in out["realigned"] or r.ref not in priors:
            continue
        p, R_ref = priors[r.ref], _pair_ref_rotation(r.geom)
        if _gate(p, p.C, R_ref, cfg):
            corrected[r.ref] = Pose(p.C, R_ref, p.H, p.Gs, p.capture_time, p.src, p.gps_accuracy_m)
            out["realigned"][r.ref] = ("pair_similarity_ref" if r.geom.get("solver") == "similarity"
                                       else "pair_aligned_ref")
    for r in pairs:
        if not is_georeferenced(statuses.get(r.ref)) and r.ref not in out["realigned"]:
            continue                                     # that tile's pose is still a guess
        ref_pose = corrected[r.ref]
        closing = seam_closing_ground(ref_pose.R, ref_pose.C, R, C, r.b_ref, r.b_new)
        if closing is None or closing["n"] < cfg.min_rel_inliers:
            continue
        agl = float(C[2] - closing["ground_alt"])
        if cfg.min_agl_m <= agl <= cfg.max_agl_m:
            ground.observe(closing["ground_alt"])
            out["ground_pairs"].append(dict(ref=r.ref, ground_alt_enu=closing["ground_alt"], agl_m=agl,
                                            n=closing["n"], across_m=closing["across_m"], spread_m=closing["spread_m"]))
    if ground.known and used is not None and used.b_ref is not None and used.ref in corrected:
        ref_pose = corrected[used.ref]
        seam = seam_error(ref_pose.R, ref_pose.C, R, C, ground.value, used.b_ref, used.b_new)
        if seam["n"] > 0:                                # never publish inf/NaN: the state file is JSON
            out["seam"] = dict(ref=used.ref, median_m=seam["median"], p90_m=seam["p90"], n=seam["n"])
    return out
```

### 7.5 realtime/osfm_session.py 的修改
(a) 顶部 import：`from . import pair_geometry`、`from .ground_model import GroundModel`。
(b) Session.__init__：删除 self.ground_alt / self.ground_src 两个属性的赋值，改为
```python
        # Ground height on the reference ENU U axis. Unknown until a source provides it:
        # --ground-alt, DJI relative altitude, --assumed-agl (provisional) or the image pairs.
        self.ground = GroundModel(cfg.ground_window, cfg.reproject_tol_m, cfg.reproject_tol_frac,
                                  cfg.ground_stable_pairs)
        self._ground_argument = ground_alt      # geographic height from --ground-alt, converted on first ingest
        self.mount = None                       # learned camera-frame offset (Bias.dR), set by the worker
        self.priors, self.exifs, self.cameras, self.focals = {}, {}, {}, {}
        self.track_yaw_ok = {}                  # name -> prior heading really is a flight direction
```
(c) 新增只读属性和方法：
```python
    @property
    def ground_alt(self):
        return self.ground.value

    @property
    def ground_src(self):
        return self.ground.src

    def agl(self, name):
        """Height above the CURRENT ground estimate; None while the scale is unknown."""
        if not self.ground.known:
            return None
        return float(self.priors[name].C[2] - self.ground.value)

    def footprint(self, name):
        """(agl, gx, gy): ground size along the image x / y axes; None while the scale is unknown."""
        agl = self.agl(name)
        if agl is None or agl <= 0:
            return None
        d, focal = self.exifs[name], self.focals[name]
        return agl, agl * d["width"] / focal, agl * d["height"] / focal

    def _init_ground(self, g, relative, center):
        """First available source wins; called for every image until the ground is known."""
        if self.ground.known:
            return
        if self._ground_argument is not None:
            # CLI altitude is geographic; the intersection plane uses reference ENU U.
            self.ground.set_fixed(self.reference.to_topocentric(
                self.reference.lat, self.reference.lon, self._ground_argument)[2], "argument_enu")
        elif relative is not None:
            self.ground.set_fixed(self.reference.to_topocentric(
                g["latitude"], g["longitude"], g["altitude"] - relative)[2], "absolute_minus_relative")
        elif self.cfg.assumed_agl_m > 0:
            self.ground.set_assumed(center[2] - self.cfg.assumed_agl_m)
        # Otherwise the ground stays unknown until an image pair provides it. Never invent a height.
```
(d) Session.ingest：把 RC1 那一整段（`if self.ground_alt is None: ... elif self.ground_src == "argument": ...`）替换为一行 `self._init_ground(g, d.get("relative_altitude"), center)`；无姿态分支记录航迹方向是否可信：
```python
            yaw, track = 0.0, False
            if self.priors:
                previous = min(self.priors.values(), key=lambda p: abs(p.capture_time - shot_time))
                movement = center[:2] - previous.C[:2]
                if shot_time < previous.capture_time:
                    movement = -movement
                if np.linalg.norm(movement) > 0.1:
                    yaw = np.degrees(np.arctan2(movement[0], movement[1]))
                    # Across a strip change the "movement" is the jump between strips, not a heading.
                    track = abs(previous.capture_time - shot_time) <= self.cfg.strip_gap_s
                else:
                    from .pose import ypr_from_R_wc
                    yaw = ypr_from_R_wc(previous.R)[0]
            rotation, src = R_wc_from_ypr(yaw, -90, 0), "nadir_assumed"
            self.track_yaw_ok[name] = track
```
高度：`height = float(center[2] - self.ground.value) if self.ground.known else 0.0   # 0 = unknown`；末尾 `self.priors[name], self.exifs[name], self.focals[name] = prior, d, focal`。
(e) 新增 Session._georeference_pair：
```python
    def _georeference_pair(self, rel, ref, name, p1, p2, cam1, cam2, inliers):
        """Scale, ground height and absolute attitude of one pair (see pair_geometry.py)."""
        index = np.asarray(inliers, dtype=np.int64).reshape(-1)
        if rel.R is None or len(index) < self.cfg.min_rel_inliers:
            index = np.arange(len(p1))          # two-view solver failed: the plane-induced candidates use all matches
        rel.b_ref = np.asarray(cam1.pixel_bearing_many(p1[index]), dtype=float)
        rel.b_new = np.asarray(cam2.pixel_bearing_many(p2[index]), dtype=float)
        prior_ref, prior_new = self.priors[ref], self.priors[name]
        R_ref, R_new = prior_ref.R, prior_new.R
        if self.mount is not None:              # priors corrected by the learned mount offset
            R_ref, R_new = self.mount @ R_ref, self.mount @ R_new
        attitude = prior_ref.src == "opk" and prior_new.src == "opk"
        options = {key: getattr(self.cfg, key) for key in (
            "gps_rel_accuracy_m", "min_pair_baseline_m", "max_pair_scale_sigma", "min_parallax_deg",
            "min_agl_m", "max_agl_m")}
        geom = pair_geometry.estimate_pair_geometry(
            rel.b_ref, rel.b_new, rel.R, rel.t, prior_ref.C, prior_new.C, options,
            up_ref_prior=R_ref @ np.array([0.0, 0.0, 1.0]) if attitude else None,
            R_rel_expected=R_new @ R_ref.T)
        if not geom["ok"]:
            self.last_errors.append(f"pair {ref}: {geom['reason']}")
            geom = pair_geometry.similarity_geometry(rel.b_ref, rel.b_new, prior_ref.C, prior_new.C, options)
        if geom["ok"]:
            if geom["solver"] == "homography":  # ODM's two-view answer was not admissible on this flat scene
                rel.R, rel.method = geom["R_rel"], "homography"
            rel.geom = geom
```
(f) Session.orient(self, name, yaw_hint=None, max_candidates=None)：
```python
        candidates = select_candidates(name, self.done, self.priors, self.cfg,
                                       footprint=self.footprint(name), yaw_deg=yaw_hint)
        if max_candidates:
            candidates = candidates[:max_candidates]
        ...
                    baseline = float(np.linalg.norm(self.priors[ref].C[:2] - self.priors[name].C[:2]))
                    agl = self.agl(name)
                    # B/H needs a height. While the scale is unknown decide on the metric baseline alone.
                    general = baseline >= self.cfg.min_pair_baseline_m and (
                        agl is None or baseline / max(agl, 1e-6) >= self.cfg.bh_min_rel)
                    if general:
                        R, t, inliers, report = self.reconstruction.two_view_reconstruction_general(...)   # 原调用不变
                        method = report.get("method", "failed") if R is not None else "failed"
                    else:
                        R, inliers = self.reconstruction.two_view_reconstruction_rotation_only(...)       # 原调用不变
                        t, method = None, "rotation_only"
                    ...（diagnostic 计算不变）
                    rel = Rel(ref, len(matches), len(inliers), method, R, t, diagnostic)
                    if general:
                        self._georeference_pair(rel, ref, name, p1, p2, cam1, cam2, inliers)
                    rels.append(rel)
        ...
            # A two-image window adds nothing to the pair solution above, and OpenSfM only bootstraps from
            # pairs where >= 30 % of the matches are NOT explained by a pure rotation; narrow lenses over
            # flat ground never pass that test. Without attitude metadata its alignment also assumes a
            # perfectly nadir camera, which would disagree with the pair-based tiles.
            attitude = self.priors[name].src == "opk"
            if (not max_candidates and len(window) >= self.cfg.window_min_shots
                    and (attitude or self.cfg.window_without_attitude) and span >= 1.0
                    and any(r.method in ("5_point", "plane_based") and r.n_inl >= self.cfg.min_rel_inliers for r in rels)):
                ...（窗口重建代码不变）
```
（原来用 `bh = baseline / max(self.priors[name].H, 1e-6)` 和 `bh >= bh_min_rel` 判断走哪种解法，现在改成上面的 `general`。）

### 7.6 realtime/live_mosaic.py 的修改
(a) parser()：--ground-alt 加 help“地面高程（米，与照片 GPS 高度同一基准）；给定后不再自动估计”；新增
```python
    p.add_argument("--assumed-agl", type=float, default=0.0,
                   help="计划航高（米，相对地面）。只在影像推算出地面高程之前临时使用；不给则先不贴图")
```
main() 里在构造 cfg 之后：--ground-alt 与 --assumed-agl 同时给 → 报错；负值 → 报错；`cfg.assumed_agl_m = float(args.assumed_agl)`。
(b) restore_work(state, sfm, work, watcher, tiles, order)：对每条恢复的记录登记贴图状态（其余逻辑不变，`record = copy.deepcopy(saved)` 提到 if 之外）：
```python
            record = copy.deepcopy(saved)
            drawn = bool(saved.get("png"))
            status = saved.get("status", "prior")
            tiles[name] = dict(record=record, prior=prior, focal=focal, path=path,
                               initial=(corrected[name], "prior" if status == "waiting_scale" else status),
                               pose_status="prior" if status == "waiting_scale" else status,
                               drawn=corrected[name] if drawn else None,
                               ground_used=saved.get("ground_alt_enu") if drawn else None,
                               settled=drawn and bool(saved.get("ground_settled")))
            order.append(name)
```
(c) run()：import 改为 `from .ground_model import GroundModel`、`from .pose import (Pose, ypr_from_R_wc, pose_delta, decide_ex, settle_pair, update_bias, rotation_angle, PRIOR_LIKE)`；恢复 session 时加一条检查：
```python
        if original.get("ground_src") == "gps_minus_30_assumed":
            raise ValueError("该 session 由旧版本生成：地面高程是“首张 GPS 高度减 30 米”的假设值，贴图尺度不可信。请新建 session 重新处理")
```
(d) worker() 开头：
```python
            sfm = Session(work / "opensfm", cfg, args.ground_alt)
            if args.resume and original.get("ground_model"):
                restored = GroundModel.from_json(original["ground_model"], window=cfg.ground_window,
                                                 tol_m=cfg.reproject_tol_m, tol_frac=cfg.reproject_tol_frac,
                                                 stable_pairs=cfg.ground_stable_pairs)
                if restored.known:
                    sfm.ground = restored
            elif args.resume and original.get("ground_src") in GroundModel.FIXED:
                sfm.ground.set_fixed(original["ground_alt_enu"], original["ground_src"])
            # name -> dict(record, prior, focal, path,
            #              initial=(Pose, status) shown before orientation, pose_status=status of corrected[name],
            #              drawn=Pose of the PNG on disk or None, ground_used, settled)
            tiles, order = {}, []
            redraw = deque()                 # tiles to (re)draw whatever their age: new attitude / never drawn
            corrected, jobs = restore_work(state, sfm, work, watcher, tiles, order)
            redraw.extend(name for name in order if not tiles[name]["record"].get("png"))
            state.set_runtime(ground_src=sfm.ground_src, ground_alt_enu=sfm.ground_alt)
            bias = None
            retired = []
            ready.set()

            def save_session():
                original.update(ground_alt=args.ground_alt, ground_alt_enu=sfm.ground.value,
                                ground_src=sfm.ground.src, ground_model=sfm.ground.to_json(), config=asdict(cfg))
                temporary = options_path.with_suffix(".tmp")
                temporary.write_text(json.dumps(original, indent=2), encoding="utf-8")
                os.replace(str(temporary), str(options_path))
                state.set_runtime(ground_src=sfm.ground.src, ground_alt_enu=sfm.ground.value,
                                  ground_pairs=len(sfm.ground.samples), ground_spread_m=sfm.ground.spread())
```
(e) render()：record.update(...) 里追加 `ground_alt_enu=float(sfm.ground.value), ground_src=sfm.ground.src, ground_settled=bool(sfm.ground.reliable), agl_m=float(C[2] - sfm.ground.value)`。
(f) 新增的内部函数：
```python
            def publish_tile(name, draw=True):
                """Publish the current pose of one image; draw it when the ground height is known."""
                tile = tiles[name]
                record, pose = tile["record"], corrected[name]
                previous_png, previous_rev = record.get("png"), record.get("rev", 0)
                record["rev"] = previous_rev + 1
                if draw and sfm.ground.known:
                    try:
                        render(record, name, tile["prior"], pose.C, pose.R, tile["focal"], tile["path"])
                    except Exception:
                        record["rev"] = previous_rev          # nothing was published under the new number
                        raise
                    tile.update(drawn=pose, ground_used=sfm.ground.value, settled=sfm.ground.reliable)
                    if name in redraw:
                        redraw.remove(name)
                # A guessed pose without a picture is shown as "waiting", whatever the guess is called.
                waiting = not record.get("png") and tile["pose_status"] in PRIOR_LIKE
                record["status"] = "waiting_scale" if waiting else tile["pose_status"]
                state.publish(record)
                # Allow in-flight browsers time to fetch the preceding revision.
                if previous_png and previous_png != record.get("png"):
                    retired.append((time.monotonic()+30, output / "overlays" / Path(previous_png).name))

            def reproject_stale(limit):
                """(Re)draw at most `limit` tiles and return how many were drawn.

                First the tiles queued in `redraw` (attitude changed, or never drawn because the scale was
                unknown), then the newest tiles that were drawn before the ground estimate had settled and
                whose height is now out of date. Tiles drawn with a settled estimate keep their own height:
                over slowly changing terrain the running median follows the aircraft.
                """
                if not sfm.ground.known:
                    return 0
                drawn = 0
                for name in list(redraw) + list(reversed(order[-cfg.reproject_last_n:])):
                    if drawn >= limit:
                        break
                    tile, forced = tiles.get(name), name in redraw
                    if forced:
                        redraw.remove(name)
                    if tile is None:
                        continue
                    agl = float(corrected[name].C[2] - sfm.ground.value)
                    if not forced and (tile["settled"] or not sfm.ground.stale(tile["ground_used"], agl)):
                        continue
                    try:
                        publish_tile(name)
                    except FootprintError as exc:
                        # Not retried until the ground moves again.
                        tile["ground_used"], tile["settled"] = sfm.ground.value, sfm.ground.reliable
                        tile["record"]["msg"] = tile["record"].get("msg", "") + "; 重投影失败: " + str(exc)
                    drawn += 1
                return drawn

            def heading_hint(prior):
                """Image-up azimuth of the georeferenced frame nearest in time; None before the first one."""
                best = None
                for other in order[-20:]:
                    if tiles[other]["pose_status"] in PRIOR_LIKE:
                        continue
                    gap = abs(corrected[other].capture_time - prior.capture_time)
                    if best is None or gap < best[0]:
                        best = (gap, other)
                return None if best is None else float(ypr_from_R_wc(corrected[best[1]].R)[0])

            def same_pose(a, b):
                return (a is not None and float(np.linalg.norm(a.C - b.C)) < 0.01
                        and rotation_angle(a.R @ b.R.T) < 0.02)

            def usable_bias(name, prior):
                """The learned offset only means something on top of a real attitude or a real flight direction."""
                return bias if prior.src == "opk" or sfm.track_yaw_ok.get(name) else None

            def pair_summary(geom):
                if not isinstance(geom, dict) or not geom.get("ok"):
                    return {}
                keys = ("solver", "up_src", "agl_new", "baseline_m", "scale_sigma", "tilt_new_deg",
                        "plane_inlier_ratio", "parallax_deg")
                return {"geom": {key: geom[key] for key in keys if key in geom}}
```
(g) 入库分支（`if not incoming.empty():` 里 try 块的主体；`name = None` 放在 try 之前，except 里若 name 已赋值则 `tiles.pop(name, None); corrected.pop(name, None)` 并从 redraw 移除）：
```python
                        path = copy_event(event, work / "images")
                        name, d, prior, focal = sfm.ingest(path, event.capture_time)
                        if sfm.ground.src != original.get("ground_src"):
                            save_session()
                        record["pose_prior"] = pose_record(prior, prior.C, prior.R)
                        if prior.src == "nadir_assumed":
                            record["msg"] = "无姿态元数据：先按垂直向下、图像上方朝航向显示，随后由相对定向和 GPS 基线求姿态"
                        initial, status0 = prior, "prior"
                        if prior.src != "opk":
                            # No attitude metadata: start from the camera-to-track offset learned from the
                            # frames already georeferenced (mount tilt, image-up direction, crab angle).
                            status0, C0, R0, _ = decide_ex(prior, None, [], usable_bias(name, prior), corrected, cfg,
                                                           priors=sfm.priors)
                            initial = Pose(C0, R0, prior.H, prior.Gs, prior.capture_time, prior.src, prior.gps_accuracy_m)
                        record["status"] = status0
                        corrected[name] = initial
                        tiles[name] = dict(record=record, prior=prior, focal=focal, path=path,
                                           initial=(initial, status0), pose_status=status0, drawn=None,
                                           ground_used=None, settled=False)
                        if sfm.ground.known:
                            render(record, name, prior, initial.C, initial.R, focal, path)
                            tiles[name].update(drawn=initial, ground_used=sfm.ground.value, settled=sfm.ground.reliable)
                            if sfm.ground.src == "assumed_agl":
                                record["msg"] += "；地面高程暂按 --assumed-agl，影像推算出结果后自动更新"
                        else:
                            # No height source yet: publish without a picture instead of inventing a scale.
                            record["status"] = "waiting_scale"
                            record["msg"] += "；地面高程未知，等第一对重叠影像推算出尺度后再贴图"
                            redraw.append(name)
                        record["prior_latency_s"] = time.time() - event.arrival_time
                        record["lag_s"] = record["prior_latency_s"]
                        state.publish(record)
                        order.append(name)
                        jobs.append((record, name, prior, focal, path))
```
(h) 定向分支（`if jobs:` 整段，替换原来的 try/except 和其后的发布、回收 _r0.png 代码）：
```python
                if jobs:
                    record, name, prior, focal, path = jobs.popleft()
                    prior_record = copy.deepcopy(record)
                    start = time.perf_counter()
                    state.set_runtime(busy=True, queue_length=incoming.qsize()+len(jobs))
                    try:
                        lag = time.time() - record.get("resumed_at", record["arrival_time"])
                        win, rels, used = None, [], None
                        behind = cfg.backlog_policy == "latest" and lag > cfg.max_lag_s
                        # Until the scale is reliable every frame is oriented: without it nothing can be drawn.
                        if behind and lag > cfg.backlog_skip_factor * cfg.max_lag_s and sfm.ground.reliable:
                            # Hopelessly behind: no matching. Skipped frames are not references afterwards.
                            status, C, R, used = decide_ex(prior, None, [], usable_bias(name, prior), corrected, cfg,
                                                           priors=sfm.priors)
                            if status == "prior":
                                status = "prior_backlog"
                            record["msg"] += "；积压：跳过匹配"
                        else:
                            # Moderately behind: match the previous frame only. With < 50 % forward overlap
                            # skipping a frame would break the chain, because only neighbours overlap.
                            win, rels, timings = sfm.orient(name, yaw_hint=heading_hint(prior),
                                                            max_candidates=1 if behind else None)
                            record["timing_ms"].update(timings)
                            if sfm.last_errors:
                                record["msg"] += "; " + "; ".join(sfm.last_errors)
                            record["rel"] = [dict(ref=r.ref, n_matches=r.n_matches, n_inl=r.n_inl, method=r.method,
                                                  angle_deg=r.angle_deg, **pair_summary(r.geom)) for r in rels]
                            status, C, R, used = decide_ex(prior, win, rels, usable_bias(name, prior), corrected, cfg,
                                                           priors=sfm.priors)
                            if win and status != "sfm_window":
                                record["msg"] += "；窗口解超出门限，已降级"
                        tile = tiles[name]
                        corrected[name] = Pose(C, R, prior.H, prior.Gs, prior.capture_time, prior.src, prior.gps_accuracy_m)
                        statuses = {other: item["pose_status"] for other, item in tiles.items()}
                        settled = settle_pair(status, C, R, used, rels, corrected, sfm.priors, statuses, sfm.ground, cfg)
                        for ref, ref_status in settled["realigned"].items():
                            if ref in tiles:                          # re-draw with the attitude it just received
                                tiles[ref]["pose_status"] = ref_status
                                tiles[ref]["record"]["complete"] = True
                                if ref not in redraw:
                                    redraw.append(ref)
                        if settled["ground_pairs"]:
                            record["ground_pairs"] = settled["ground_pairs"]
                            save_session()
                        if settled["seam"]:
                            record["seam"] = settled["seam"]
                        tile["pose_status"] = status
                        record["complete"] = True
                        record["timing_ms"]["sfm_total"] = (time.perf_counter() - start) * 1000
                        record["lag_s"] = time.time() - record["arrival_time"]
                        if prior.src == "opk":
                            learn = status in ("sfm_window", "pair_aligned", "relative_chain")
                        else:
                            # Camera-to-track offset: only from georeferenced frames whose prior heading is a
                            # real flight direction (not the first frame of a flight or of a strip).
                            learn = status in ("sfm_window", "pair_aligned") and bool(sfm.track_yaw_ok.get(name))
                        if learn:
                            bias = update_bias(bias, prior, C, R)
                            sfm.mount = bias.dR
                        # Publishing is the last step: a failure before it leaves the previous revision untouched.
                        agl = float(C[2] - sfm.ground.value) if sfm.ground.known else 0.0
                        publish_tile(name, draw=not same_pose(tile["drawn"], corrected[name])
                                     or sfm.ground.stale(tile["ground_used"], agl))
                        if not record.get("png") and name not in redraw:
                            redraw.append(name)                       # drawn as soon as the scale is known
                    except Exception as exc:
                        # Keep what was on screen before this job: the pose shown at ingest and its picture.
                        timings = record["timing_ms"]
                        record = prior_record
                        record["timing_ms"].update(timings)
                        tile = tiles[name]
                        corrected[name], tile["pose_status"] = tile["initial"]
                        record.update(status=tile["pose_status"] if record.get("png") else "waiting_scale",
                                      rev=record.get("rev", 0) + 1, complete=True,
                                      msg=record["msg"] + "; SfM: " + str(exc))
                        record["timing_ms"]["sfm_total"] = (time.perf_counter() - start) * 1000
                        record["lag_s"] = time.time() - record["arrival_time"]
                        tile["record"] = record
                        if not same_pose(tile["drawn"], corrected[name]) and name not in redraw:
                            redraw.append(name)                       # also covers "never drawn"
                        state.publish(record)
                        LOG.exception("SfM 失败，保留先验 %s", name)
                    state.set_runtime(last_timing_ms=record["timing_ms"], lag_s=record["lag_s"])
                    LOG.info("%s %s lag=%.2fs", record["id"], record["status"], record["lag_s"])
                    reproject_stale(cfg.max_reproject_per_cycle)
                elif not reproject_stale(cfg.max_reproject_per_cycle):
                    state.set_runtime(busy=False, queue_length=0)
                    stop.wait(.05)
```

### 7.7 测试（新增，放到本机现有测试目录，import 路径按本机调整）
(a) tests/synthetic.py（完整）
```python
"""Synthetic near-nadir flights for geometry tests (numpy only; no OpenSfM, no image files)."""
import numpy as np

from realtime.pose import R_wc_from_ypr

TX, TY, F_PX = 0.45, 0.30, 2653.3          # 40 mm lens on a 36 x 24 mm sensor, 2388 x 1592 px image


def bearings(x):
    h = np.column_stack([x, np.ones(len(x))])
    return h / np.linalg.norm(h, axis=1, keepdims=True)


class Flight:
    """Strips of `m` shots flown in alternating directions over flat ground with a little relief.

    The camera is fixed to the airframe: image-up points along the heading (+crab) and the mount is
    pitched by `mount_pitch` degrees. GPS positions carry Gaussian noise; there is no attitude metadata.
    """

    def __init__(self, seed=0, strips=1, m=7, spacing=42.0, side=60.0, alt=139.0, ground=13.0, mount_pitch=0.0,
                 crab=2.0, jitter=0.3, gps_sigma=0.3, gps_sigma_z=0.4, relief_frac=0.15, px_noise=0.5):
        rng = np.random.default_rng(seed)
        self.rng, self.ground = rng, ground
        self.names, C, self.R, self.t = [], [], [], []
        for s in range(strips):
            az = 90.0 if s % 2 == 0 else 270.0
            for i in range(m):
                x = spacing * i if s % 2 == 0 else spacing * (m - 1 - i)
                self.names.append("abcdefgh"[s] + str(i))
                C.append([x, side * s, alt + rng.normal(0, 0.3)])
                self.R.append(R_wc_from_ypr(az + crab + rng.normal(0, jitter), -90 + mount_pitch + rng.normal(0, jitter),
                                            rng.normal(0, jitter)))
                self.t.append(2.0 * (s * (m + 10) + i))
        self.C = np.array(C)
        self.G = self.C + np.column_stack([rng.normal(0, gps_sigma, (len(C), 2)), rng.normal(0, gps_sigma_z, len(C))])
        n = 5000 * len(C)
        P = np.column_stack([rng.uniform(-150, spacing * m + 150, n), rng.uniform(-150, side * (strips - 1) + 150, n),
                             np.full(n, ground)])
        high = rng.random(n) < relief_frac
        P[high, 2] += rng.uniform(1.0, 8.0, high.sum())
        self.obs = []
        for i in range(len(C)):
            Xc = (P - self.C[i]) @ self.R[i].T
            x = Xc[:, :2] / Xc[:, 2:3]
            vis = (Xc[:, 2] > 0) & (np.abs(x[:, 0]) < TX) & (np.abs(x[:, 1]) < TY)
            self.obs.append((x + rng.normal(0, px_noise / F_PX, x.shape), vis))

    def match(self, i, j, cap=250):
        """Bearings of the points seen in both images (ref = i, new = j)."""
        idx = np.nonzero(self.obs[i][1] & self.obs[j][1])[0]
        if len(idx) > cap:
            idx = self.rng.choice(idx, cap, replace=False)
        return bearings(self.obs[i][0][idx]), bearings(self.obs[j][0][idx])

    def relative(self, i, j):
        """What two_view_reconstruction_general(ref=i, new=j) should return: x_new = R @ x_ref + t, |t| = 1."""
        R = self.R[j] @ self.R[i].T
        t = self.R[j] @ (self.C[i] - self.C[j])
        return R, t / np.linalg.norm(t)
```
(b) tests/test_pair_geometry.py（完整）
```python
import unittest

import numpy as np

from realtime import pair_geometry as pg
from realtime.pose import ypr_from_R_wc, wrap180, rotation_angle
from realtime.tests.synthetic import Flight


def rot_err(Ra, Rb):
    return rotation_angle(np.asarray(Ra) @ np.asarray(Rb).T)


class PairGeometryTest(unittest.TestCase):
    def test_scale_heading_and_tilt(self):
        for seed, kw in enumerate([dict(), dict(mount_pitch=7.0, crab=-5.0), dict(mount_pitch=-6.0), dict(relief_frac=0.0, crab=4.0)]):
            fl = Flight(seed, m=2, gps_sigma=0.0, gps_sigma_z=0.0, **kw)
            b_ref, b_new = fl.match(0, 1)
            R, t = fl.relative(0, 1)
            g = pg.estimate_pair_geometry(b_ref, b_new, R, t, fl.G[0], fl.G[1])
            self.assertTrue(g["ok"], g.get("reason"))
            self.assertEqual(g["up_src"], "ground_plane")
            self.assertAlmostEqual(g["agl_new"] / (fl.C[1][2] - fl.ground), 1.0, delta=0.01)
            self.assertLess(rot_err(g["R_wc_ref"], fl.R[0]), 0.3)
            self.assertLess(rot_err(g["R_wc_new"], fl.R[1]), 0.3)
            closing = pg.seam_closing_ground(g["R_wc_ref"], fl.G[0], g["R_wc_new"], fl.G[1], b_ref, b_new)
            self.assertAlmostEqual(closing["ground_alt"], fl.ground, delta=1.0)
            seam = pg.seam_error(g["R_wc_ref"], fl.G[0], g["R_wc_new"], fl.G[1], closing["ground_alt"], b_ref, b_new)
            self.assertLess(seam["median"], 0.3)

    def test_gps_noise_budget(self):
        errs = []
        for seed in range(20):
            fl = Flight(100 + seed, m=2, gps_sigma=0.3)
            b_ref, b_new = fl.match(0, 1)
            g = pg.estimate_pair_geometry(b_ref, b_new, *fl.relative(0, 1), fl.G[0], fl.G[1])
            self.assertTrue(g["ok"], g.get("reason"))
            errs.append(abs(g["agl_new"] / (fl.C[1][2] - fl.ground) - 1.0))
        self.assertLess(np.median(errs), 0.02)             # ~ sqrt(2) * 0.3 m / 42 m

    def test_planar_twin_is_not_used(self):
        fl = Flight(7, m=2, relief_frac=0.0, gps_sigma=0.0, gps_sigma_z=0.0)
        b_ref, b_new = fl.match(0, 1)
        R_true, _ = fl.relative(0, 1)
        twins = pg.homography_candidates(b_ref, b_new)
        self.assertGreaterEqual(len(twins), 2)
        wrong = max(twins, key=lambda c: rot_err(c[0], R_true))
        self.assertGreater(rot_err(wrong[0], R_true), 5.0)
        g = pg.estimate_pair_geometry(b_ref, b_new, wrong[0], wrong[1], fl.G[0], fl.G[1])
        self.assertTrue(g["ok"], g.get("reason"))
        self.assertEqual(g["solver"], "homography")
        self.assertAlmostEqual(g["agl_new"] / (fl.C[1][2] - fl.ground), 1.0, delta=0.02)
        g = pg.estimate_pair_geometry(b_ref, b_new, None, None, fl.G[0], fl.G[1])      # two-view solver failed
        self.assertTrue(g["ok"], g.get("reason"))

    def test_degenerate_pairs_are_rejected(self):
        fl = Flight(3, m=2, spacing=3.0)
        b_ref, b_new = fl.match(0, 1)
        g = pg.estimate_pair_geometry(b_ref, b_new, *fl.relative(0, 1), fl.G[0], fl.G[1])
        self.assertFalse(g["ok"])
        self.assertEqual(g["reason"], "short_baseline")
        fl = Flight(4, m=2, spacing=8.0)                     # sqrt(2) * 0.5 / 8 > 0.08
        b_ref, b_new = fl.match(0, 1)
        g = pg.estimate_pair_geometry(b_ref, b_new, *fl.relative(0, 1), fl.C[0], fl.C[1])
        self.assertEqual(g["reason"], "scale_uncertain")
        fl = Flight(5, m=2)
        b_ref, b_new = fl.match(0, 1)
        R, _ = fl.relative(0, 1)
        g = pg.estimate_pair_geometry(b_ref, b_new, R, np.array([0.0, 0.0, 1.0]), fl.G[0], fl.G[1], dict(max_rel_tilt_dev_deg=0.0))
        self.assertFalse(g["ok"])                            # nothing admissible -> caller falls back

    def test_opposite_strips_with_tilted_fixed_camera(self):
        fl = Flight(9, strips=2, m=4, mount_pitch=7.0, gps_sigma=0.0, gps_sigma_z=0.0)
        i, j = 3, 4                                          # last shot of strip a, first of strip b (same x)
        b_ref, b_new = fl.match(i, j)
        g = pg.estimate_pair_geometry(b_ref, b_new, *fl.relative(i, j), fl.G[i], fl.G[j])
        self.assertTrue(g["ok"], g.get("reason"))            # optical axes differ by ~14 deg here
        self.assertLess(rot_err(g["R_wc_new"], fl.R[j]), 0.5)

    def test_similarity_fallback_heading_in_all_quadrants(self):
        for seed in range(4):
            fl = Flight(20 + seed, m=2, crab=3.0, jitter=0.0, relief_frac=0.0, gps_sigma=0.0, gps_sigma_z=0.0)
            # rotate the whole problem about the vertical so that the track points into each quadrant
            a = np.radians(5.0 + 90.0 * seed)
            Q = np.array([[np.cos(a), np.sin(a), 0], [-np.sin(a), np.cos(a), 0], [0, 0, 1]])   # clockwise by a
            G = fl.G @ Q.T
            R_new = fl.R[1] @ Q.T
            b_ref, b_new = fl.match(0, 1)
            g = pg.similarity_geometry(b_ref, b_new, G[0], G[1])
            self.assertTrue(g["ok"], g.get("reason"))
            self.assertLess(abs(wrap180(g["yaw_new"] - ypr_from_R_wc(R_new)[0])), 0.5)
            self.assertAlmostEqual(g["agl_ref"] / (fl.C[0][2] - fl.ground), 1.0, delta=0.01)


if __name__ == "__main__":
    unittest.main()
```
(c) tests/test_flow.py（3 项，完整代码在 realtime_fix_reference.zip）：用 Flight(seed, strips=2, m=7, mount_pitch=6.0, crab=3.0)，按 live_mosaic 的顺序逐张调用 select_candidates → estimate_pair_geometry → decide_ex → settle_pair（先验 = 正下视 + 航迹方向，H=0），断言：ground.src == "sfm_seam"；地面误差 < 3% 航高；没有任何帧停留在 PRIOR_LIKE；所有帧（含两条航带的首帧）姿态误差 < 3°；同航带相邻接缝中位 < 1.0 m、跨航带 < 1.5 m；对照项：旧逻辑（正下视 + 航迹方向 + 完全正确的地面）跨航带接缝 > 10 m；Flight(5, strips=1, m=3) 的首张状态为 pair_aligned_ref。若参考目录不存在，按此描述自行实现，不得放松这些阈值。
(d) tests/test_worker_flow.py（9 项，完整代码在 realtime_fix_reference.zip）：用 unittest.mock.patch.dict(sys.modules, …) 把 realtime.footprint、realtime.state、realtime.watcher、realtime.server、output.img2kml 换成桩，把 osfm_session.Session 换成不调用 OpenSfM 的子类（重写 __init__/ingest/orient，复用真实的 _init_ground/agl/footprint/_georeference_pair），把 live_mosaic.ROOT 指到临时目录，然后调用真实的 live_mosaic.run()；桩 State 用 json.dumps(record, allow_nan=False) 保证发布内容是合法 JSON。测试项：无高度无姿态（全部贴出、状态只有 pair_aligned / pair_aligned_ref、ground_src=sfm_seam、地面误差 < 3%、姿态 < 3°、按发布位姿量的接缝中位 < 1.5 m、首条记录是无 PNG 的 waiting_scale、所有带 PNG 的发布 ground_src 都是 sfm_seam 且航高在 126±8 m、rev 严格递增、session.json 里有 ground_model 且样本 ≥ 5）；--assumed-agl 是临时值；--ground-alt 永不被覆盖；--ground-alt 0（GPS 高度当航高）接缝 > 3 m；恢复 session 保留地面模型；旧 session（gps_minus_30_assumed）拒绝恢复；lag 8 s 时每帧只匹配 1 对且结果不变；lag 100 s 时跳过的帧为 prior_bias 且姿态 < 3°；相机朝后 / 朝侧安装（crab=183 / 93）仍然对齐。

### 参考：沙盒验证结果（用于判断真实数据结果是否合理）
- worker 循环端到端（合成两条反向航带各 7 张，航高 126 m、间距 42 m、旁向 60 m、固定俯仰 6° 偏航 3°、GPS 噪声 0.3 m、无姿态无相对高度）：14/14 贴出；pair_aligned ×13 + pair_aligned_ref ×1；地面 13.33 m（真值 13.0）；姿态误差中位 0.35°、最大 0.97°；按实际发布的位姿量接缝：航向中位 0.75 m（最大 1.20），旁向中位 0.54 m（最大 0.86）。
- --ground-alt 0（GPS 高度当航高）：航向 4.58 m，旁向 6.37 m；--ground-alt 13（真值）：0.74 / 0.46 m；--assumed-agl 100：先按 100 m 贴，随后自动重贴到 124→126 m，最终 0.76 / 0.53 m。
- 旧逻辑对照：即使给完全正确的地面高程，相机固定俯仰 0°/3°/7° 时相邻航带接缝 2.4 / 15.8 / 33.7 m。
- 单对精度（GPS 噪声 0.3 m，B = 42 m）：航高误差中位约 0.7%（p95 约 2%），航向 0.3°（p95 1.1°）；每对几何计算 13–21 ms。
````

------

## 核实结果

**1. 相机（赛尔 ShareUAV 6100 系列）：基本符合，有两处需要注意。**

- 多个经销商页面和赛尔官方博客都写明：6100 系列为 6100 万像素全画幅背照式传感器，40 mm 定焦（可换 56 mm）。

- 6100 SDK 的经销商页面写的是 Sony IMX455、像元 3.76 µm；SHARE 6100X 的规格书写的是 9552 × 6368、3.76 µm、36×24 mm。

- 不一致之处

  ：

  - 6100 X-Port 的 V2.2 手册给的是 9504 × 6336 px、传感器 35.7 × 23.8 mm，多家经销商也写 35.7 × 23.8 mm。用户照片 2388 × 1592 正好是 9552 × 6368 的 1/4，说明这台相机更接近 6100X 的规格。
  - 我没有查到任何资料把 EXIF 型号字符串 `S6100_X_40` 对应到某个具体型号。
  - 如果传感器宽度是 35.7 mm，焦距应为约 2675.6 px，而不是 2653.3 px，差约 0.8%。这对本方案基本没有影响：航高由 GPS 基线定尺度，焦距误差会按比例同时进入航高和“足迹 = 航高 × 宽度 / 焦距”，两者大部分抵消。Prompt 里没有改这个数字。

- **安装方式**：X-Port 标配三轴云台，手册写了可以拆掉云台，用 J30J-15P 线缆和机身底部四个螺孔硬连接到固定翼或垂起平台。所以这台相机可能在云台上，也可能是硬连接，必须问用户。方案不依赖这一点：无姿态相机只检查倾斜 ≤ 25°，安装偏置靠学习得到。

- POS 文件

  ：相机有独立的 POS 卡槽（TF 卡，盘符名 “GPS”），用赛尔航测管家（Share Data Manager）导出，手册要求核对照片与 POS 是否一一对应。屏幕上的 RTK 状态码为 16 单点 / 34 浮点 / 50 固定。

  - **没查到** 6100 的 POS 文件具体有哪些字段，也就是是否包含 omega/phi/kappa 或 yaw/pitch/roll。
  - 赛尔另一篇关于五镜头倾斜相机的文章说，处理后外方位元素（EO）会写进 EXIF 和 POS 文本。EO 通常包括角元素，但这只是推测。
  - 如果用户手里有随片 POS 文件，它很可能是比 EXIF 更好的位置来源，甚至可能带姿态，见下文“需要用户确认的假设”。

**2. EXIF 高程基准：方案本身不依赖基准，但“地面约 12–13 m”是否合理无法最终判定。**

- Exif 标准（2.3x）把 GPSAltitude 定义为相对 GPSAltitudeRef 所指参考面（海平面）的高度，标准本身没有指定椭球或大地水准面模型。
- 实际设备常写成 WGS84 椭球高，Virtual Surveyor、fast.io 等资料都这样说明无人机照片的 GPSAltitude。
- 盐城一带地面海拔很低：国家林业和草原局《国际湿地城市｜江苏盐城》称“全市地势平坦，大部分地区海拔不足5米”，中国天气网江苏站《关于盐城》称“绝大部分地区海拔不足5米，废黄河两岸为地势最高处，海拔4-6米”。
- 盐城附近的大地水准面差距（高程异常）**没有查到可靠数值**。CNGG2011 论文只给出全国范围 −67.901 m 到 27.996 m；EGM2008 在华东的精度约 12 cm。
- 结论：
  - 如果 GPS 高度是椭球高，地面椭球高 ≈ 正常高（约 2–5 m）+ 当地高程异常。只要后者是正几米到十米左右（未核实），12–13 m 就说得通。
  - 如果 GPS 高度是海拔，12–13 m 比实际高约 8–10 m，处在 ±6–8 m 测量不确定度的边缘。
  - 这两种情况都不影响修复：地面高程和相机高度在同一基准里一起估计，离地高度只取两者之差。

**3. OpenSfM：与 RC4 的描述一致，并补充一个发现。**

- 以下内容按 mapillary/OpenSfM main 分支的 

  ```
  reconstruction.py
  ```

   核对：

  - `two_view_reconstruction_general` 先跑 5 点法和平面法，取内点多的那个。返回值是 `cv2.Rodrigues(R_curr.T)` 和 `-R_curr.T·t_curr`，含义与 `x_new = Rodrigues(R)·x_ref + t` 一致。
  - `_pair_reconstructability_arguments` 的阈值是 `4 * five_point_algo_threshold`，默认 0.004，即 0.016。
  - `pairwise_reconstructability` 要求 `outlier_ratio >= 0.3`，否则得分为 0。OpenSfM 文档《Incremental reconstruction algorithm》原文为：“We compute the number of outliers of the model and accept it only if the portion of outliers is larger than 30%.”
  - OpenDroneMap 社区用户 joelmeijering 在 2024-06-07 的帖子《Reconstruction failed when explicitly setting correct focal ratio》（基于 ODM 3.5.0 所用的 OpenSfM 分支）报告过同一现象：在 camera_models.json 里填入约 2.2 的正确焦距比后，只有 planar 模式能重建；所有像对的外点比例都低于 0.3，全部被拒绝。

- **未核实**：“公共 track ≥ 50”这一条没在我读到的代码段里找到。Prompt 里没有引用这个数字作为依据。

- **补充发现**：main 分支的 `two_view_reconstruction_plane_based` 用 `np.argmax(map(len, motion_inliers))` 选单应分解的解。在 Python 3 下对 map 对象取 argmax 恒为 0，也就是总取第一个解。这进一步说明平地上需要单独评估单应候选。已写入 Prompt 的 RC4，并要求以本机 OpenSfM 源码为准核对。

- **未完全核实**：`align_orientation_prior` 的取值为 horizontal / vertical / no_roll，默认 horizontal。`align.py` 里 vertical 的含义是“假设相机朝下看地面”。`align_method: orientation_prior` 这个具体取值我没在源码里直接看到。

**4. OpenCV：一致。**

- `decomposeHomographyMat` 最多返回 4 组（R, t, n），即 2 个不同解加上各自的“相反解”；`rotations[k]`/`translations[k]` 是从源相机到目标相机的坐标变换，与 `x_new = R_rel·x_ref + t` 一致。
- `estimateAffinePartial2D` 估计的是 4 自由度变换（平移 + 旋转 + 均匀缩放），即相似变换。
- `findHomography` 的 RANSAC 阈值单位与输入点相同。代码里输入的是归一化坐标 x/z，所以 0.004 约等于 0.004 rad，在 f = 2653 px 时约 10.6 px。

**5. 摄影测量依据：有可引用的出处。**

- Ma、Soatto、Košecká、Sastry 的教材（Chapter 5, *Reconstruction from two calibrated views*）给出：本质矩阵对应 4 组位姿解，并单独讨论了平面场景的单应矩阵。
- Horn 的 *Recovering Baseline and Orientation from 'Essential' Matrix* 说明：一个本质矩阵恰好对应两组基线/姿态组合。
- 一项位姿估计专利的综述中写道：内参已知、平面未知时，两视图存在两个本质矩阵解，除非基线垂直于平面。
- Tsai 与 Longuet-Higgins 给出了平面两视图两种解释的闭式解。
- 基高比与高程精度的关系（σZ ≈ (H/B)·(H/f)·σpx）是摄影测量的标准结论，但我没有查到可直接引用的具体教材页码，报告里不引用具体出处。

**6. Cesium：一致。**

- `SingleTileImageryProvider` 假定图像是地理投影（WGS84/EPSG:4326），用 GeographicTilingScheme 渲染，按经纬度矩形铺在球面或地形表面上。所以接入地形不会改变贴图之间的水平缺口。
- World Terrain 来自 Cesium ion，需要 ion token。
- 我核实的是当前文档，没有逐字核对 1.117 版。
- **风险提示**：如果当前 viewer.html 用的是带高度的 Entity rectangle，而不是影像图层，那么启用地形后贴图可能被地形遮住。这是“不接入地形”的又一个理由。

**7. 相机标定入口：一致。**

- OpenSfM 在项目目录读取 `camera_models_overrides.json`，结构与 `camera_models.json` 相同，优先级高于内置数据库和 EXIF。
- ODM 每次处理都会生成 `cameras.json`，可以通过 `--cameras` 传给其他数据集复用，常配合 `--use-fixed-camera-params`。
- 赛尔宣称相机“出厂经过双重（室内/室外）精密测绘标定”，但**没查到** 61 MP 全画幅 + 40 mm 镜头的具体畸变量级。

**8. Codex 提示词写法：Prompt 已按以下建议组织。**

- OpenAI Codex 的《Best practices》页面建议：
  - 长期规则放进 AGENTS.md，任务 Prompt 只写本次任务。原文为：“Think of AGENTS.md as an open-format README for agents. It loads into context automatically”。
  - 写清构建和测试命令，让代理能自己验证；
  - 多步骤任务先做计划；
  - 每个任务都给出目标、上下文、约束和完成标准。指南入门清单原文为：“Give Codex the right goal, context, constraints, and done-when”。
- 对应到 Prompt：第 0 步要求先读代码、跑基线测试、列计划；每一步都给了自检命令，并要求小步提交；验收标准写成可执行命令。
- 这次没有要求 Codex 修改 AGENTS.md，可作为后续改进。

## 待确认 / 风险（不改参考代码，只列出来）

- **测试 import 路径**：`test_pair_geometry.py` 用的是 `from realtime.tests.synthetic import Flight`，第七节却写“放到本机现有测试目录”。如果本机测试不在 `realtime/tests/`，Codex 需要调整 import，但不能改测试逻辑。Prompt 第 8 步已写明。
- **坐标一致性**：`_georeference_pair` 里的 `p1/p2` 必须是传给 `two_view_reconstruction_general` 的同一组 OpenSfM 归一化坐标，否则 `pixel_bearing_many` 算出的方位向量是错的。Prompt 第 5 步已要求核对。
- **homography 分支**：走 homography 时 `rel.R` 会被换成 3×3 矩阵，`rel.method` 换成 `"homography"`。`decide_ex` 的 relative_chain 和 rotation_only 不会对它调用 `_rel_rotation`，但如果本机还有其他地方用到 `rel.R`，就要确认能处理矩阵形式。
- **FootprintError**：`reproject_stale` 里捕获的 `FootprintError` 要从本机 `footprint.py` 导入，名字以本机为准。
- **焦距**：照片 EXIF 按 36 mm 等效计算出 2653.3 px，手册传感器宽 35.7 mm 对应约 2675.6 px。按上面的分析，这一差异对贴图尺寸基本没有影响。
- **积压时**：航带首帧可能保持猜测的航向（已列为已知限制）。

## 需要用户确认的假设

1. 相机是装在三轴云台上（X-Port 标配），还是拆掉云台用 J30J 硬连接在固定翼或垂起机上？

2. 有没有随片 POS 文件（相机 TF 卡里的 “GPS” 盘，或赛尔航测管家导出的 POS 文本）？如果有，里面是否带姿态角？那会是比 EXIF 更好的位置和姿态来源。

3. GPS 是单点、RTK 还是 PPK？相机屏幕显示的状态码是 16、34 还是 50？这决定 `gps_rel_accuracy_m` 用 0.5 m 是否偏保守。

4. 拍摄间隔是多少？X-Port 手册给的最小间隔是 1.2 s，Aeromotus 写的是 ≥ 0.8 s。

5. 监视目录里是否全部是 4 倍降采样的 2388 × 1592 影像？

6. 计划航高大约多少（米，相对地面）？如果知道，可以用 `--assumed-agl` 让首批照片先贴出来，之后会被自动替换。

7. # 修复“相邻照片不拼接”：GPS 没错，错的是尺度和姿态（附给 Codex 的修复 Prompt）

   GPS 没有问题，问题出在程序上：它没有读到相对高度，就假设“航高 = 30 m”，而实际航高约 126 m，所以每张贴图只有实际大小的约 1/4.75；另外它从不使用相对定向求出的尺度，也没有可靠的相机姿态，于是明显重叠的 X_006_00048 和 X_006_00049 被画成了两块相隔约 25 m 的小图。

   ## TL;DR

   - **根因**：经纬度和影像内容是对得上的。真正的错误有两个：一是尺度，程序没有相对高度时按“首张 GPS 高度 − 30 m”当地面，即航高 30 m，实测离地高度约 126 m；二是缺少姿态，这批照片没有 XMP、没有姿态角，程序只能按正下视加航迹方向去猜。修复办法：用“相对定向 + 两张图的 GPS 基线”算出尺度、地面高程和绝对姿态，位置仍然用 GPS；尺度没确定之前不贴图，估计值变了就重贴。
   - **能不能直接拿 GPS 高度当离地高度？不建议作为修复。**这样做等于现有参数 `--ground-alt 0`。实测离地高度约 126 m，GPS 高度是 138–139 m，大了 9–10%，而且每条接缝还会错开约 4–5 m。如果只想先快速看一下效果，`--ground-alt 12` 更接近实际。
   - **下一步**：先把 `realtime_fix_reference.zip` 解压到 `D:\opendronemap\cesium\realtime_fix_reference\`（与 `realtime\`、`output\` 平级），再把下面整段 Prompt 交给 Codex。改完后**必须新建 session**：旧 session 的地面高程是假设出来的，新代码会拒绝恢复它。

   ## 对 Codex 两份文档的评价

   **诊断文档（结论“假设航高 30 m 导致尺度错误”）：数字对，结论对，但不完整。**

   - 它给的数字与我从截图反算的结果一致：
     - GPS 间距 42.03 m，程序算出的离地高度 26.31 / 26.80 m，边缘缺口 25.38 m；
     - 单应估计的重叠约 45%（我测的航向重叠约 44%）；
     - 匹配 178 对、内点 177 个，说明相对定向本身是成功的。
   - 它漏掉了另外六个问题（下文 RC2–RC7）：
     - 相对定向的内点被丢掉，尺度从不回传；
     - 候选帧筛选用的是错误的足迹，而且门限 0.5 过严；
     - 窗口 SfM 对这台相机结构性地起不了步；
     - 没有姿态时只能“猜”；
     - 贴图只有 rev 0/1 两个版本，不会重投影；
     - 没有接缝指标。
   - 只把高度改对还不够。模拟显示，即使给出完全正确的地面高程，只要相机有 3°/7° 的固定俯仰，相邻航带的接缝仍有 15.8 / 33.7 m。

   **世界地形文档（建议接入 Cesium World Terrain）：不是这次的修复，列为非目标。**

   - 贴图在 Cesium 里按经纬度矩形放置。`SingleTileImageryProvider` 按地理投影（WGS84/EPSG:4326）渲染，影像层铺在球面或地形表面上。
   - 地形只改变“铺在哪个曲面上”，不改变贴图四角的经纬度，所以缺口一个像素也不会变。
   - `createWorldTerrainAsync()` 走的是 Cesium ion。CesiumJS 参考文档的 Ion 命名空间写明：“An ion access token is only required if you are using any ion related APIs. A default access token is provided for evaluation purposes only.”

   ------

   ## 给 Codex 的 Prompt

   ````
   # 任务：修复 OpenDroneMap/OpenSfM 实时定向 + Cesium 贴图的“尺度错误 / 姿态缺失 / 贴图不重投影”问题
   
   你在用户的 Windows 机器上工作，工程根目录 D:\opendronemap\cesium\。请先通读本 Prompt，再读代码，再动手。凡是本 Prompt 没有贴出、你需要改的文件（footprint.py、state.py、report.py、watcher.py、server.py、output/viewer.html、tools/replay.py、现有测试），一律以本机代码为准核对并适配，不要凭空假设它们的接口。
   
   ## 背景与约定（已核实）
   - 目录：realtime\（config.py、pose.py、osfm_session.py、live_mosaic.py、footprint.py、state.py、report.py、watcher.py、server.py、odm_env.py、测试）、output\（viewer.html、img2kml.py、config.js、README.md、live\<session>\overlays|kml）、work\<session>\（session.json、images、opensfm）、tools\replay.py、tools\check_viewer.cjs、docs\BENCHMARK.md。
   - 启动：在激活的 ODM 环境里 `python -m realtime.live_mosaic --watch <目录> [--ground-alt X] [--session S] [--resume] ...`，浏览器打开 http://127.0.0.1:8080/output/viewer.html?live=1。
   - 流程：watcher 发现新图 → worker 线程 Session.ingest()（读 EXIF，建先验位姿）→ 发布 rev 0 贴图 → 排队 Session.orient()（OpenSfM 特征、select_candidates 选参考帧、matching.match_images_with_pairs、reconstruction.two_view_reconstruction_general，可选窗口 incremental_reconstruction）→ pose.decide() → footprint_enu() 求四角 → warp_to_geographic() 出 PNG → State.publish() → viewer 轮询显示。
   - OpenSfM：ODM master（VERSION 3.6.2）内置，提交 118771173cdf2ece8869f8b4e363d56a3d0b0c5c，位于 <ODM>/SuperBuild/install/bin/opensfm/opensfm/；本机版本可能更旧（已有 inspect.signature 兼容垫片，保留）。
   - 坐标约定：相机系 x 右 / y 下 / z 前；世界系 ENU；R_wc 为世界→相机；R_wc_from_ypr(yaw,pitch,roll) / ypr_from_R_wc(R) 采用 im_to_ground 约定（yaw = 图像“上方”的方位角，pitch = −90 为正下视）。
   - two_view_reconstruction_general(p_ref, p_new, cam_ref, cam_new, threshold, iterations, check_reversal, reversal_ratio) 返回 (R 旋转向量或 None, t 或 None, 内点下标, report)，含义 x_new = Rodrigues(R)·x_ref + t，t 无尺度（已对照 OpenSfM 源码：返回 cv2.Rodrigues(R_curr.T) 与 -R_curr.T·t_curr，即第二个相机的 OpenSfM 位姿）。
   
   ## 数据事实
   - 相机 Make ShareUAV，Model S6100_X_40（赛尔 6100 系列，61 MP 全画幅，40 mm 定焦）；原始 9552×6368，监视目录 D:\yancheng_compressed\wz_flight2 中是 4 倍降采样的 2388×1592；FocalLength 40 mm、FocalLengthIn35mmFilm 40 → f ≈ 2653.3 px；tan(半视场) = 0.45 × 0.30。
   - GPS：33.317°N、120.291°E（江苏盐城，平坦农田）；X_006_00038 高度 144.657 m，X_006_00048/00049 约 138–139.5 m；GPSAltitudeRef 为空（ASCII NUL），GPSImgDirection 为 NaN；没有 XMP、没有姿态、没有相对高度；Orientation = 1。
   - 现象：明显重叠的 X_006_00048 与 X_006_00049 显示为两个相距约 25 m 的小贴图。
   - 从截图反算：同名点视差 884 px（图高 1592 px）→ 航向重叠约 44%；GSD = 42.03 m / 884 px = 4.76 cm/px；离地高度 ≈ 126.2 m（±5%）；足迹 ≈ 113.6 × 75.7 m；需要放大 4.75×；地面高程约 12–13 m（±6–8 m，与 GPS 高度同一基准）；两图尺度比 1.02、相对旋转 −0.8°。程序当前算的离地高度是 26.31 / 26.80 m，足迹 23.68×15.79 m。结论：GPS 水平位置正确，错的是尺度与姿态。
   
   ## 不要做的事
   1. 不要再引入任何假设的高度（包括“GPS 高度减某个常数”“GPS 高度当航高”）。尺度未知时就不出 PNG。
   2. 不要为了通过测试或验收而放松任何门限或测试阈值；达不到就如实报告。
   3. 不要改动与本问题无关的行为（watcher 轮询、服务器、KML 导出、DJI/OPK 数据的处理路径等）。
   4. 不要接入 Cesium World Terrain / DEM（它不改变贴图经纬度，不能修复缺口，还需要 ion token）。
   5. 不要把 realtime_fix_reference 里的空 __init__.py 拷进工程。
   
   ## ① 需要修改的具体文件路径和方法名称
   
   | 文件 | 方法 / 位置 | 改什么 |
   |---|---|---|
   | realtime/pair_geometry.py（新增） | unit, triangulate_midpoint, fit_plane_ransac, homography_candidates, _geometry_for, estimate_pair_geometry, similarity_geometry, ground_points, seam_error, seam_closing_ground, DEFAULTS | 像对地理定向：尺度、地面高程、绝对姿态；接缝误差与接缝闭合高度 |
   | realtime/ground_model.py（新增） | GroundModel | 地面高程来源优先级、滑动中位数、是否需要重投影、持久化 |
   | realtime/config.py | Config | min_overlap 0.5→0.2（含义改为面积重叠率）；新增尺度/地面/像对/积压字段 |
   | realtime/pose.py | 顶部常量 PRIOR_LIKE / GEOREFERENCED、is_georeferenced；Rel（加 geom/b_ref/b_new）；prior_pose（返回值）；overlap_fraction（新增）；select_candidates（重写）；absolute_pose_ok、_gate、decide_ex、decide（兼容包装）、_pair_ref_rotation、settle_pair（新增） | 新状态机、新门限、选帧用真实足迹 |
   | realtime/osfm_session.py | import；Session.__init__；ground_alt / ground_src（只读属性）；agl、footprint、_init_ground（新增）；Session.ingest；_georeference_pair（新增）；Session.orient | 删除“GPS−30 m”兜底；保留内点方位向量并做像对地理定向；窗口 SfM 只在有姿态时尝试 |
   | realtime/live_mosaic.py | parser（--assumed-agl，--ground-alt help）；main（互斥/负值检查）；restore_work；run（import、旧 session 拒绝恢复）；worker 开头、save_session；render（记录字段）；publish_tile、reproject_stale、heading_hint、same_pose、usable_bias、pair_summary（新增内部函数）；入库分支；定向分支 | 等尺度、重投影队列、settle_pair、积压降级 |
   | realtime/footprint.py（未见，需核对） | footprint_enu(R, C, ground_alt, focal, w, h, cfg) | 确认只用传入的 ground_alt，不从 Pose.H 另算航高；FootprintError 的导入路径 |
   | realtime/state.py（未见，需核对） | publish / set_runtime / 序列化 | 允许无 png 的记录、rev > 1；新增字段 ground_alt_enu / ground_src / ground_settled / agl_m / ground_pairs / seam / rel[].geom；运行时字段 ground_pairs / ground_spread_m；必须输出合法 JSON |
   | realtime/report.py（未见，需核对） | 统计输出 | 新状态计入统计；输出接缝中位数 / p90、地面估计 |
   | output/viewer.html（未见，需核对） | 图层管理、图例、状态栏 | 无 png 不建图层；同 id rev 增大时替换图层；新状态图例；状态栏显示地面高程 / 航高 / 接缝；图层上限 60 与 reproject_last_n 一致 |
   | tools/replay.py（未见，需核对） | 参数透传 | 透传 --assumed-agl；结束时打印统计 |
   | 测试 | 新增 synthetic.py、test_pair_geometry.py、test_flow.py、test_worker_flow.py；更新现有 test_candidates / test_session_fallback / test_decide / test_footprint / test_math / test_resume / test_state / test_watcher / test_server / test_kml 中编码旧行为的断言 | 新增 18 项全部通过；旧断言按新行为修改，不得放松新测试阈值 |
   | output/README.md、docs/BENCHMARK.md | 文档 | 说明新参数、新状态、新建 session 的要求、接缝指标 |
   
   ## ② 原逻辑的问题分析与修改目标
   
   RC1（直接原因）realtime/osfm_session.py::Session.ingest，原第 193–197 行：
   ```python
           if self.ground_alt is None:
               relative = d.get("relative_altitude")
               altitude = g["altitude"] - (relative if relative is not None else 30.0)
               self.ground_alt = float(self.reference.to_topocentric(g["latitude"], g["longitude"], altitude)[2])
               self.ground_src = "absolute_minus_relative" if relative is not None else "gps_minus_30_assumed"
   ```
   没有相对高度时把“首张 GPS 高度 − 30 m”当地面 = 假设航高 30 m；实际约 126 m，足迹只有实际的 1/4.75。（这条兜底来自上一版 Prompt 里含糊的“GPSAltitude−30 并告警”描述。）
   
   RC2 Session.orient 已算出相对定向（177 个内点），但只保存 `rels.append(Rel(ref, len(matches), len(inliers), method, R, t, diagnostic))`，内点下标丢失、从不三角化；pose.py::decide 的 relative_chain 分支（原第 165–166 行）
   ```python
           R = _rel_rotation(r) @ corrected[r.ref].R
           C = prior.C + corrected[r.ref].C - priors[r.ref].C
   ```
   只传递旋转、继承参考帧的位置改正，尺度从不反馈。
   
   RC3 pose.py::select_candidates（原第 108 行）
   ```python
           if 1.0 - baseline / max(current.Gs, 1e-6) < cfg.min_overlap:
               continue
   ```
   current.Gs 是按假设航高算的短边足迹且各向同性，min_overlap=0.5：除时间最近一帧外全被排除；即使尺度正确，44% 航向重叠也过不了 0.5；旁向相邻航带还被拿短边判断。
   
   RC4 两张图的窗口永远重建不起来：OpenSfM incremental_reconstruction 选起始像对时，_pair_reconstructability_arguments 用阈值 4×five_point_algo_threshold（默认 0.004 → 0.016），pairwise_reconstructability 要求“不能被纯旋转模型解释的 track 比例”≥ 0.3，否则得分 0、该像对不作为起始对。按本相机（tan 半视场 0.45×0.30，B/H = 0.333）模拟：正下视时该比例 0.00，倾斜 7° 时 0.24；且航向重叠 44% < 50%，沿航带没有三视 track。sfm_window 对这台相机和这种重叠度结构性不可用，状态永远是 relative_chain。另外 OpenSfM main 分支 two_view_reconstruction_plane_based 用 np.argmax(map(len, motion_inliers)) 选单应分解的解，在 Python 3 下对 map 对象取 argmax 恒为 0，等于总取第一个分解解——这正是平地上要额外评估单应候选的原因之一（以本机 OpenSfM 源码为准核对）。
   
   RC5 没有姿态元数据 → 先验 = 正下视 + 航迹方向（首张 yaw = 0；航带首帧的“航迹方向”其实是跨航带位移）；pose_ok 又用这个猜测去卡改正量（yaw 20°、倾斜 10°）。
   
   RC6 只有 rev 0 / rev 1（`record.update(status=status, rev=1, ...)`，只回收 _r0.png）：尺度确定前发布的贴图永不重投影；恢复 session 沿用假设的地面高程。
   
   RC7 没有任何几何验收指标（接缝误差），错误没被自动发现。
   
   修改目标：
   - 不依赖任何人工填写的高度、也不依赖姿态元数据，仅用“相对定向 + 两张图的 GPS 位置”得到尺度、地面高程和绝对姿态；位置始终保持 GPS。
   - 尺度未知时不贴图（状态 waiting_scale）；地面或姿态估计变化时重贴（rev 单调递增）。
   - 每对计算接缝误差（seam.median_m / p90_m），作为验收指标。
   - 保留 DJI/OPK（有姿态、有相对高度）的原有行为。
   
   非目标：DEM / 起伏地形建模（单一水平地面模型）；Cesium World Terrain；相机标定（可选改进，见边界条件 6）；GPS-快门时间同步校正。
   
   ## ③ 详细的修改步骤与边界条件
   
   ### 第 0 步：读代码、跑现有测试、处理参考实现目录
   1. 通读 realtime\ 下全部 .py、output\viewer.html、tools\replay.py、现有测试；找到本仓库运行测试的命令（README / BENCHMARK / 测试文件头），先跑一遍并记录基线结果。
   2. 检查 D:\opendronemap\cesium\realtime_fix_reference\ 是否存在：
      - 存在：以其中文件为准。先在该目录运行 `python -m unittest discover -s realtime/tests -t .`，应输出 `Ran 18 tests ... OK`（只需 numpy + opencv-python）。然后：新增文件（pair_geometry.py、ground_model.py、tests/synthetic.py、test_pair_geometry.py、test_flow.py、test_worker_flow.py）原样复制；四个修改文件（pose.py、config.py、osfm_session.py、live_mosaic.py）与本机当前版本对比合并——PATCH.diff 是相对用户 11 月 13 日上传版本的 unified diff（pose +160/−32、config +21/−1、osfm_session +106/−22、live_mosaic +232/−41）；若本机在 11 月 13 日之后又有改动，保留本机改动再套用 PATCH.diff 的变化。不要拷贝空的 __init__.py。
      - 不存在：按本 Prompt 第④部分的代码实现。
   3. 先列出你的实施计划（文件 × 步骤），再开始改；每完成一步跑一次相关测试，小步提交（如使用 git，每步一个 commit）。
   
   ### 第 1 步：realtime/pair_geometry.py（新增）
   按 ④-7.1 逐字创建。自检：`python -c "import realtime.pair_geometry"`；跑 test_pair_geometry.py（6 项）。
   
   ### 第 2 步：realtime/ground_model.py（新增）
   按 ④-7.2 逐字创建。自检：导入；from_json 对 gps_minus_30_assumed 返回 unknown。
   
   ### 第 3 步：realtime/config.py
   按 ④-7.3 修改 min_overlap 默认值并追加字段；现有字段保持不变。自检：asdict(Config()) 可 JSON 序列化。
   
   ### 第 4 步：realtime/pose.py
   按 ④-7.4 (a)–(e)。pose_ok、pose_delta、_rel_rotation、update_bias 不变。确认 _rel_rotation 只用于 5_point / plane_based / rotation_only（homography 方法的 rel.R 会被替换成 3×3 矩阵）。自检：现有 test_decide / test_candidates 中编码旧行为的断言（期望 min_overlap=0.5 的筛选结果、期望无姿态先验被 pose_ok 拒绝）按新行为改写；test_flow.py 3 项通过。
   
   ### 第 5 步：realtime/osfm_session.py
   按 ④-7.5 (a)–(f)。注意：p1/p2 必须是传给 two_view_reconstruction_general 的同一组坐标（OpenSfM 归一化图像坐标），cam.pixel_bearing_many 才正确。自检：全工程 `findstr /s /n "gps_minus_30_assumed" *.py` 只剩恢复检查与 from_json 注释，不再有赋值。
   
   ### 第 6 步：realtime/live_mosaic.py
   按 ④-7.6 (a)–(h)。FootprintError 从本机 footprint.py 导入（以本机名称为准）。自检：test_worker_flow.py 9 项通过。
   
   ### 第 7 步：state.py / report.py / output/viewer.html / tools/replay.py（未见文件，核对并适配）
   - footprint.py::footprint_enu：确认只用传入的 ground_alt。
   - state.py：记录可以没有 png、rev 可以 > 1；新增字段可序列化；发布内容必须是合法 JSON（无 numpy 类型、inf、NaN；可用 json.dumps(..., allow_nan=False) 自检）。
   - report.py：新状态计入统计；输出接缝中位数 / p90 和地面估计。
   - viewer.html：无 png 不建图层；同一 id rev 增大时替换图层而不是新增；新状态（waiting_scale、pair_aligned、pair_aligned_ref、pair_similarity、pair_similarity_ref、prior_bias、prior_backlog）的图例颜色；状态栏显示地面高程 / 航高 / 接缝；图层上限 60 与 reproject_last_n 一致。
   - tools/replay.py：透传 --assumed-agl，结束时打印统计。
   自检：`node tools\check_viewer.cjs` 无错误。
   
   ### 第 8 步：测试
   新增 18 项（test_pair_geometry 6 + test_flow 3 + test_worker_flow 9）全部通过；原有测试更新后全部通过。test_pair_geometry.py 里 `from realtime.tests.synthetic import Flight` 按本机测试目录调整 import 路径，不改测试逻辑和阈值。
   
   ### 第 9 步：真实数据验证
   新建 session（不要 --resume 旧 session），不给 --ground-alt / --assumed-agl，用用户现有回放方式（tools\replay.py，参数以本机为准）把 D:\yancheng_compressed\wz_flight2 每秒送一张；结束后收集 work\<session>\session.json、state 记录、report 输出。
   
   ### 边界条件（全部必须覆盖）
   1. 第一张图 / 尚无可用像对：状态 waiting_scale，不出 PNG，记录照常发布；viewer 对没有 png 的记录不建图层。绝不凭空假设高度。
   2. 基线太短（起飞、悬停、转弯）：< 5 m 或 √2·σ/B > 0.08 → 不用于定尺度，回退 relative_chain / rotation_only。
   3. 航向重叠 < 50%：只有相邻帧重叠；不能跳帧（积压降级只匹配前一帧）。
   4. 平地二义性：two-view 解不可用时用单应候选；都不行 → 二维相似回退 → 再不行按旧链条。
   5. 坡地：地面法线与 GPS 高差不一致时不用地面整平（改用正下视假设）；单一水平面模型在起伏地形上有固有误差（非目标：DEM）。
   6. 镜头畸变未标定：三角化的航高有偏，所以地面用“接缝闭合高度”；可选改进是相机标定（OpenSfM camera_models_overrides.json / ODM --cameras cameras.json），本次不做。
   7. 固定来源：--ground-alt、DJI 相对高度永不被覆盖，但像对估计仍在后台统计（ground_pairs、ground_spread_m），便于发现填错。
   8. --assumed-agl：临时值，第一个像对估计出来后被替换，已画的贴图自动重贴。与 --ground-alt 互斥。
   9. 恢复 session：session.json 持久化 ground_model；旧 session（gps_minus_30_assumed）拒绝恢复并提示新建。
   10. 积压：lag > max_lag_s 时只匹配前一帧；lag > 3×max_lag_s 且尺度已稳定时才完全跳过匹配；尺度未稳定前每帧都要定向。
   11. 重投影限流：每个循环最多 3 张；地面未稳定期间只重画最近 60 张；强制队列不限年龄；旧 PNG 30 秒后回收；rev 单调递增。
   12. EXIF：GPSAltitudeRef 为空、GPSImgDirection 为 NaN、无 XMP 都要能正常入库（已做的兼容保留）。
   13. 相机安装方向未知（图像上方可能朝前、朝后或朝侧；可能在三轴云台上，也可能硬连接）：不得用先验航向卡像对解；_gate 对无姿态相机只检查倾斜 ≤ 25°。
   14. DJI / 有 OPK 的数据：行为保持（pose_ok 仍然生效；有相对高度时地面固定）。
   15. 发布到 state 的内容必须是合法 JSON（不能有 numpy 类型、inf、NaN）。
   16. 未见文件按第 7 步核对适配；现有测试里编码旧行为的断言（期望 gps_minus_30_assumed、期望 min_overlap=0.5 的筛选结果、期望无姿态先验被 pose_ok 拒绝）按新行为改，但不得放松新测试的阈值。
   
   已知限制（非目标）：单一水平地面模型（建筑、树木有投影差）；GPS 与快门的时间同步误差会表现为沿航向的固定偏移；严重积压时航带首帧可能保持猜测航向；Cesium World Terrain / DEM 不在本次范围。
   
   ### 验收标准（真实数据，新建 session，D:\yancheng_compressed\wz_flight2，每秒一张）
   - 全工程搜不到仍在生效的 gps_minus_30_assumed 赋值；session.json 的 ground_src == "sfm_seam"。
   - X_006_00048 / X_006_00049 的 agl_m 在 126 ± 8 m 内，ground_alt_enu 约 12–13 ± 8 m；两张贴图沿航向重叠约 40–50%，足迹约 114 × 76 m。
   - ≥ 80% 的帧状态为 pair_aligned / pair_aligned_ref；这些帧的 seam.median_m 中位数 ≤ 1.5 m、p90 ≤ 3 m。这是目标值：达不到时不要调松门限凑数，而是把实测分布、每对的 rel[].geom 和 msg 报告出来。
   - 新增 18 项测试全部通过；原有测试更新后全部通过；tools/check_viewer.cjs 无错误。
   - 报告每帧耗时（timing_ms）和 lag；若持续积压，建议调 feature_process_size。
   
   ### 最终回报内容
   改了哪些文件 / 方法；测试结果（命令与输出）；真实数据上的地面高程 / 航高 / 状态分布 / 接缝统计（中位数、p90、最大值）；与本 Prompt 不一致之处及原因；未见文件的适配说明。
   
   ## ④ 修改后的代码伪代码或关键片段
   
   ### 7.1 新文件 realtime/pair_geometry.py（完整）
   ```python
   """Two-view georeferencing: scale, ground height and absolute attitude of an image pair from
   relative orientation plus the two GPS positions (numpy + cv2 only, no OpenSfM import).
   
   Conventions (identical to realtime/pose.py and OpenSfM):
     * camera frame: x right, y down, z forward;  world frame: ENU (x east, y north, z up)
     * R_wc: world -> camera rotation;  C: camera centre in ENU
     * relative pose from reconstruction.two_view_reconstruction_general(p_ref, p_new, ...):
           x_new = R_rel @ x_ref + t_rel          (t_rel has arbitrary scale)
   """
   import numpy as np
   import cv2
   
   
   def unit(v):
       v = np.asarray(v, dtype=float)
       n = np.linalg.norm(v)
       if not np.isfinite(n) or n < 1e-12:
           raise ValueError("zero-length vector")
       return v / n
   
   
   def triangulate_midpoint(b_ref, b_new, R_rel, t_rel):
       """Mid-point triangulation in the REF camera frame with the baseline normalised to 1.
   
       Returns X (N,3), ok (N,) bool, parallax (N,) rad, O (3,) = unit vector from ref centre to new centre."""
       R_rel = np.asarray(R_rel, dtype=float)
       O = unit(-R_rel.T @ np.asarray(t_rel, dtype=float).reshape(3))
       d1 = b_ref / np.linalg.norm(b_ref, axis=1, keepdims=True)
       d2 = (b_new / np.linalg.norm(b_new, axis=1, keepdims=True)) @ R_rel      # rows = R_rel.T @ b_new_i
       e = np.einsum("ij,ij->i", d1, d2)
       den = 1.0 - e * e
       p, q = d1 @ O, d2 @ O
       with np.errstate(divide="ignore", invalid="ignore"):
           a = (p - e * q) / den
           c = (e * p - q) / den
       X = 0.5 * (a[:, None] * d1 + O + c[:, None] * d2)
       ok = (den > 1e-8) & (a > 0) & (c > 0) & np.all(np.isfinite(X), axis=1)
       return X, ok, np.arccos(np.clip(e, -1.0, 1.0)), O
   
   
   def fit_plane_ransac(X, tol, iters=300, seed=0):
       """Dominant plane n.X = d0 through points X. Returns n (unit), centroid m, inlier mask."""
       rng = np.random.default_rng(seed)
       n_pts = len(X)
       best = None
       for _ in range(iters):
           i = rng.choice(n_pts, 3, replace=False)
           n = np.cross(X[i[1]] - X[i[0]], X[i[2]] - X[i[0]])
           ln = np.linalg.norm(n)
           if ln < 1e-12:
               continue
           n /= ln
           inl = np.abs((X - X[i[0]]) @ n) < tol
           if best is None or inl.sum() > best.sum():
               best = inl
       if best is None or best.sum() < 3:
           raise ValueError("plane fit failed")
       for _ in range(2):                                   # least-squares refinement on the inliers
           m = X[best].mean(axis=0)
           n = np.linalg.svd(X[best] - m)[2][2]
           best = np.abs((X - m) @ n) < tol
           if best.sum() < 3:
               raise ValueError("plane fit failed")
       m = X[best].mean(axis=0)
       n = np.linalg.svd(X[best] - m)[2][2]
       return n, m, best
   
   
   def homography_candidates(b_ref, b_new, thr=0.004):
       """Plane-induced relative poses (R_rel, t_rel) from OpenCV's homography decomposition. On flat ground the
       5-point answer can be the planar 'twin' or a rotation-dominated solution; these are the alternatives."""
       x1 = (b_ref[:, :2] / b_ref[:, 2:3]).astype(np.float64)
       x2 = (b_new[:, :2] / b_new[:, 2:3]).astype(np.float64)
       H, mask = cv2.findHomography(x1, x2, cv2.RANSAC, thr)
       if H is None:
           return []
       _, Rs, ts, ns = cv2.decomposeHomographyMat(H, np.eye(3))
       out = []
       for R, t in zip(Rs, ts):                              # up to 4; wrong ones fail the gates downstream
           t = np.asarray(t, dtype=float).ravel()
           if np.all(np.isfinite(t)) and np.linalg.norm(t) > 1e-9:
               out.append((np.asarray(R, dtype=float), t))
       return out
   
   
   def _geometry_for(b_ref, b_new, R_rel, t_rel, C_ref, C_new, down_hint, cfg, up_ref_prior=None):
       X, ok, par, O = triangulate_midpoint(b_ref, b_new, R_rel, t_rel)
       res = dict(ok=False, reason="", n_tri=int(ok.sum()), tri_ratio=float(ok.mean()) if len(ok) else 0.0)
       if ok.sum() < cfg["min_tri_points"] or ok.mean() < cfg["min_tri_ratio"]:
           res["reason"] = "cheirality"
           return res
       X, par = X[ok], par[ok]
       res["parallax_deg"] = float(np.degrees(np.median(par)))
       if res["parallax_deg"] < cfg["min_parallax_deg"]:
           res["reason"] = "low_parallax"
           return res
       depth = np.median(np.linalg.norm(X, axis=1))
       try:
           n, m, inl = fit_plane_ransac(X, cfg["plane_tol_frac"] * depth)
       except ValueError:
           res["reason"] = "plane_fit"
           return res
       if n @ m > 0:                                         # orient: n points from the ground to the camera
           n = -n
       res["plane_inlier_ratio"] = float(inl.mean())
       res["plane_tilt_deg"] = float(np.degrees(np.arccos(np.clip(-n @ down_hint, -1, 1))))
   
       g = np.asarray(C_new, dtype=float) - np.asarray(C_ref, dtype=float)
       B_h = float(np.hypot(g[0], g[1]))
       res["baseline_m"] = B_h
       res["scale_sigma"] = float(np.sqrt(2.0) * cfg["gps_rel_accuracy_m"] / max(B_h, 1e-9))
   
       # --- choose the "up" direction in the ref camera frame --------------------------------------
       plane_ok = (res["plane_inlier_ratio"] >= cfg["min_plane_inlier_ratio"]
                   and res["plane_tilt_deg"] <= cfg["max_plane_tilt_deg"])
       if up_ref_prior is not None:                          # real attitude metadata (OPK): trust it
           up, up_src = unit(up_ref_prior), "opk"
       elif plane_ok:
           up, up_src = n, "ground_plane"
       else:                                                 # nadir assumption: mean optical axis reversed
           up, up_src = unit(-(np.array([0, 0, 1.0]) + R_rel.T @ np.array([0, 0, 1.0]))), "nadir_assumed"
       b_v = float(O @ up)
       b_h = O - b_v * up
       lb = float(np.linalg.norm(b_h))
       res["baseline_horizontal_frac"] = lb
       if lb < cfg["min_baseline_horizontal_frac"]:
           res["reason"] = "baseline_not_horizontal"       # typical for the planar 'twin' solution
           return res
       s = B_h / lb                                          # metres per model unit
       if up_src == "ground_plane" and abs(s * b_v - g[2]) > max(cfg["dz_tol_m"], cfg["dz_tol_frac"] * B_h):
           # sloping ground or biased solution: do not use the plane to level the cameras
           up, up_src = unit(-(np.array([0, 0, 1.0]) + R_rel.T @ np.array([0, 0, 1.0]))), "nadir_assumed"
           b_v = float(O @ up); b_h = O - b_v * up; lb = float(np.linalg.norm(b_h))
           if lb < cfg["min_baseline_horizontal_frac"]:
               res["reason"] = "baseline_not_horizontal"
               return res
           s = B_h / lb
   
       # --- heights above the dominant plane, measured along 'up' ----------------------------------
       h_ref = -float(np.median(X[inl] @ up))                # ground is below the camera: up.X < 0
       h_new = h_ref + b_v
       agl_ref, agl_new = s * h_ref, s * h_new
       if not (cfg["min_agl_m"] <= agl_ref <= cfg["max_agl_m"] and cfg["min_agl_m"] <= agl_new <= cfg["max_agl_m"]):
           res["reason"] = "agl_range"
           return res
   
       # --- absolute attitude: world up -> up, horizontal GPS baseline -> horizontal model baseline ----
       e1 = np.array([g[0], g[1], 0.0]) / B_h
       e3 = np.array([0.0, 0.0, 1.0])
       e2 = np.cross(e3, e1)
       c1 = b_h / lb
       c3 = up
       c2 = np.cross(c3, c1)
       R_wc_ref = np.outer(c1, e1) + np.outer(c2, e2) + np.outer(c3, e3)
       R_wc_new = R_rel @ R_wc_ref
       res.update(ok=True, up_src=up_src, scale_m_per_unit=float(s), agl_ref=float(agl_ref), agl_new=float(agl_new),
                  ground_alt=float(0.5 * ((C_ref[2] - agl_ref) + (C_new[2] - agl_new))),
                  dz_model=float(s * b_v), dz_gps=float(g[2]),
                  R_wc_ref=R_wc_ref, R_wc_new=R_wc_new,
                  tilt_ref_deg=float(np.degrees(np.arccos(np.clip(-R_wc_ref[2] @ e3, -1, 1)))),
                  tilt_new_deg=float(np.degrees(np.arccos(np.clip(-R_wc_new[2] @ e3, -1, 1)))))
       return res
   
   
   DEFAULTS = dict(min_tri_points=20, min_tri_ratio=0.7, min_parallax_deg=2.0, plane_tol_frac=0.015,
                   min_plane_inlier_ratio=0.5, max_plane_tilt_deg=35.0, min_pair_baseline_m=5.0,
                   gps_rel_accuracy_m=0.5, max_pair_scale_sigma=0.08, min_baseline_horizontal_frac=0.8,
                   dz_tol_m=3.0, dz_tol_frac=0.15, min_agl_m=5.0, max_agl_m=3000.0,
                   max_rel_tilt_dev_deg=20.0, prefer_two_view_margin_deg=3.0, similarity_thr=0.004, min_similarity_inlier_ratio=0.5)
   
   
   def estimate_pair_geometry(b_ref, b_new, R_rel, t_rel, C_ref, C_new, cfg=None, up_ref_prior=None,
                              R_rel_expected=None):
       """Scale, ground height and absolute attitude of an image pair from relative orientation + 2 GPS fixes.
   
       b_ref, b_new   : (N,3) bearings of the relative-orientation INLIERS (camera.pixel_bearing_many)
       R_rel, t_rel   : x_new = R_rel @ x_ref + t_rel (3x3 matrix or rotation vector, 3-vector of arbitrary scale);
                        may be None -> only the plane-induced candidates are tried
       C_ref, C_new   : GPS camera centres in the session ENU frame (metres)
       up_ref_prior   : world 'up' in the ref camera frame when real attitude metadata exists
                        (R_wc_prior_ref @ [0,0,1]); None for cameras without attitude
       R_rel_expected : expected relative rotation R_wc_prior_new @ R_wc_prior_ref.T (priors, ideally corrected by
                        the learned mount offset); None -> identity. Only its effect on the optical axis is used,
                        so a wrong prior heading does no harm, and opposite flight strips are handled.
   
       On a flat scene relative orientation is ambiguous (planar twin / rotation-dominated answers), so every
       candidate is evaluated and the admissible one closest to R_rel_expected wins.
       """
       cfg = dict(DEFAULTS, **(cfg or {}))
       C_ref, C_new = np.asarray(C_ref, dtype=float), np.asarray(C_new, dtype=float)
       down_hint = unit(-np.asarray(up_ref_prior, dtype=float)) if up_ref_prior is not None else np.array([0.0, 0.0, 1.0])
       R_exp = np.eye(3) if R_rel_expected is None else np.asarray(R_rel_expected, dtype=float)
       B_h = float(np.hypot(*(C_new[:2] - C_ref[:2])))
       if not np.isfinite(B_h) or B_h < cfg["min_pair_baseline_m"]:
           return dict(ok=False, reason="short_baseline", baseline_m=B_h)
       if np.sqrt(2.0) * cfg["gps_rel_accuracy_m"] / B_h > cfg["max_pair_scale_sigma"]:
           return dict(ok=False, reason="scale_uncertain", baseline_m=B_h)
       best, reasons = None, []
   
       def consider(solver, Rc, tc):
           nonlocal best
           try:
               cand = _geometry_for(b_ref, b_new, Rc, tc, C_ref, C_new, down_hint, cfg, up_ref_prior)
           except ValueError as exc:
               cand = dict(ok=False, reason="degenerate:" + str(exc))
           cand["solver"] = solver
           cand["R_rel"] = Rc
           dR = Rc @ R_exp.T
           cand["rel_rot_dev_deg"] = float(np.degrees(np.arccos(np.clip((np.trace(dR) - 1) / 2, -1, 1))))
           # optical-axis change between the two shots, compared with the expectation
           cand["rel_tilt_dev_deg"] = float(np.degrees(np.arccos(np.clip(
               (Rc.T @ [0, 0, 1.0]) @ (R_exp.T @ [0, 0, 1.0]), -1, 1))))
           if cand["ok"] and cand["rel_tilt_dev_deg"] > cfg["max_rel_tilt_dev_deg"]:
               cand["ok"], cand["reason"] = False, "rel_tilt"
           if not cand["ok"]:
               reasons.append(solver + ":" + cand["reason"])
           elif best is None:
               best = cand
           elif best["solver"] == "two_view":                 # keep ODM's own answer unless clearly less plausible
               if cand["rel_tilt_dev_deg"] + cfg["prefer_two_view_margin_deg"] < best["rel_tilt_dev_deg"]:
                   best = cand
           elif cand["rel_tilt_dev_deg"] < best["rel_tilt_dev_deg"]:
               best = cand
   
       if R_rel is not None and t_rel is not None:
           R0 = np.asarray(R_rel, dtype=float)
           if R0.shape != (3, 3):
               R0 = cv2.Rodrigues(R0.reshape(3))[0]
           consider("two_view", R0, np.asarray(t_rel, dtype=float).reshape(3))
       # The plane-induced alternatives are only needed when ODM's answer is missing, inadmissible or implausible.
       if best is None or best["rel_tilt_dev_deg"] > cfg["prefer_two_view_margin_deg"]:
           try:
               alternatives = homography_candidates(b_ref, b_new, cfg["similarity_thr"])
           except cv2.error:
               alternatives = []
           for R2, t2 in alternatives:
               consider("homography", R2, t2)
       if best is None:
           return dict(ok=False, reason=";".join(reasons) or "no_candidate")
       best["rejected"] = reasons
       return best
   
   
   def similarity_geometry(b_ref, b_new, C_ref, C_new, cfg=None):
       """Nadir / flat-ground fallback that needs no 3-D solution.
   
       For two near-nadir shots the image-to-image map is a 2-D similarity  x_ref = a * Rot(phi) * x_new + p
       (x = bearing x/z, y/z; y points DOWN).  Then
           AGL_ref = B / |p|,   AGL_new = a * AGL_ref,
           yaw_ref = azimuth(GPS baseline) - atan2(p_x, -p_y),   yaw_new = yaw_ref + phi
       where yaw is the azimuth of the image-up direction (same convention as pose.ypr_from_R_wc).
       """
       cfg = dict(DEFAULTS, **(cfg or {}))
       C_ref, C_new = np.asarray(C_ref, dtype=float), np.asarray(C_new, dtype=float)
       g = C_new - C_ref
       B_h = float(np.hypot(g[0], g[1]))
       res = dict(ok=False, reason="", baseline_m=B_h, solver="similarity")
       if B_h < cfg["min_pair_baseline_m"]:
           res["reason"] = "short_baseline"
           return res
       res["scale_sigma"] = float(np.sqrt(2.0) * cfg["gps_rel_accuracy_m"] / B_h)
       if res["scale_sigma"] > cfg["max_pair_scale_sigma"]:
           res["reason"] = "scale_uncertain"
           return res
       x1 = (b_ref[:, :2] / b_ref[:, 2:3]).astype(np.float32)
       x2 = (b_new[:, :2] / b_new[:, 2:3]).astype(np.float32)
       A, inl = cv2.estimateAffinePartial2D(x2, x1, method=cv2.RANSAC, ransacReprojThreshold=cfg["similarity_thr"],
                                            maxIters=2000, confidence=0.999)
       if A is None or inl is None or int(inl.sum()) < cfg["min_tri_points"]:
           res["reason"] = "similarity_fit"
           return res
       res["inlier_ratio"] = float(inl.mean())
       if res["inlier_ratio"] < cfg["min_similarity_inlier_ratio"]:
           res["reason"] = "similarity_inliers"
           return res
       a = float(np.hypot(A[0, 0], A[1, 0]))
       phi = float(np.degrees(np.arctan2(A[1, 0], A[0, 0])))
       p = A[:, 2].astype(float)
       lp = float(np.hypot(p[0], p[1]))
       if lp < np.tan(np.radians(cfg["min_parallax_deg"])) or not (0.8 <= a <= 1.25):
           res["reason"] = "low_parallax" if lp < np.tan(np.radians(cfg["min_parallax_deg"])) else "scale_change"
           return res
       agl_ref = B_h / lp
       agl_new = a * agl_ref
       if not (cfg["min_agl_m"] <= agl_ref <= cfg["max_agl_m"] and cfg["min_agl_m"] <= agl_new <= cfg["max_agl_m"]):
           res["reason"] = "agl_range"
           return res
       yaw_ref = float(np.degrees(np.arctan2(g[0], g[1]) - np.arctan2(p[0], -p[1])))
       res.update(ok=True, up_src="nadir_assumed", agl_ref=float(agl_ref), agl_new=float(agl_new),
                  yaw_ref=(yaw_ref + 180.0) % 360.0 - 180.0, yaw_new=(yaw_ref + phi + 180.0) % 360.0 - 180.0,
                  ground_alt=float(0.5 * ((C_ref[2] - agl_ref) + (C_new[2] - agl_new))))
       return res
   
   
   def ground_points(R_wc, C, ground_alt, bearings):
       """Intersect camera rays with the horizontal plane z = ground_alt. Returns (N,2) ENU and a validity mask."""
       d = bearings @ R_wc                                   # rows = R_wc.T @ b_i  (world directions)
       ok = d[:, 2] < -1e-6
       k = (C[2] - ground_alt) / -d[:, 2]
       return C[:2] + d[:, :2] * k[:, None], ok
   
   
   def seam_error(R_ref, C_ref, R_new, C_new, ground_alt, b_ref, b_new):
       """Distance on the ground between the two projections of each matched point (metres)."""
       g1, ok1 = ground_points(R_ref, C_ref, ground_alt, b_ref)
       g2, ok2 = ground_points(R_new, C_new, ground_alt, b_new)
       ok = ok1 & ok2
       if ok.sum() == 0:
           return dict(n=0, median=float("inf"), p90=float("inf"))
       e = np.linalg.norm(g1[ok] - g2[ok], axis=1)
       return dict(n=int(ok.sum()), median=float(np.median(e)), p90=float(np.percentile(e, 90)))
   
   
   def seam_closing_ground(R_ref, C_ref, R_new, C_new, b_ref, b_new):
       """Ground height (ENU U) for which the two tiles, rendered with EXACTLY these poses, agree along the
       baseline.  For every match  g_new(z) - g_ref(z) = a_k - z * c_k  is linear in the ground height z, so
       z_k = (a_k . e) / (c_k . e)  with e = unit horizontal baseline; the answer is the median over matches.
       Also returns the remaining across-track offset (metres) and the number of usable matches."""
       C_ref, C_new = np.asarray(C_ref, dtype=float), np.asarray(C_new, dtype=float)
       g = C_new[:2] - C_ref[:2]
       B = float(np.hypot(*g))
       if B < 1e-6:
           return None
       e = g / B
       d1 = b_ref @ R_ref
       d2 = b_new @ R_new
       ok = (d1[:, 2] < -1e-6) & (d2[:, 2] < -1e-6)
       D1 = d1[ok, :2] / -d1[ok, 2:3]
       D2 = d2[ok, :2] / -d2[ok, 2:3]
       a = g + C_new[2] * D2 - C_ref[2] * D1
       c = D2 - D1
       den = c @ e
       use = np.abs(den) > 1e-3
       if use.sum() < 8:
           return None
       z = float(np.median((a[use] @ e) / den[use]))
       perp = np.array([-e[1], e[0]])
       resid = a[use] - z * c[use]
       return dict(ground_alt=z, across_m=float(np.median(resid @ perp)), along_m=float(np.median(resid @ e)),
                   n=int(use.sum()), spread_m=float(1.4826 * np.median(np.abs((a[use] @ e) / den[use] - z))))
   ```
   
   ### 7.2 新文件 realtime/ground_model.py（完整）
   ```python
   """Ground elevation used for the planar mosaic."""
   from collections import deque
   
   import numpy as np
   
   
   class GroundModel:
       """Ground height on the session ENU 'U' axis. The OpenSfM reference altitude is 0, so U ~= GPS altitude.
   
       Sources, strongest first:
         argument_enu             --ground-alt given by the operator (never overwritten)
         absolute_minus_relative  DJI AbsoluteAltitude - RelativeAltitude of the first image (never overwritten)
         sfm_seam                 running median of per-pair seam-closing estimates
         assumed_agl              --assumed-agl (provisional, replaced by the first sfm_seam estimate)
         None                     unknown: nothing may be rendered or excluded on the basis of a footprint
       """
       FIXED = ("argument_enu", "absolute_minus_relative")
   
       def __init__(self, window=25, tol_m=0.5, tol_frac=0.01, stable_pairs=5):
           self.value, self.src = None, None
           self.samples = deque(maxlen=window)
           self.tol_m, self.tol_frac, self.stable_pairs = tol_m, tol_frac, stable_pairs
   
       known = property(lambda self: self.value is not None)
       fixed = property(lambda self: self.src in self.FIXED)
       reliable = property(lambda self: self.fixed or (self.src == "sfm_seam" and len(self.samples) >= self.stable_pairs))
   
       def set_fixed(self, value, src):
           assert src in self.FIXED
           self.value, self.src = float(value), src
   
       def set_assumed(self, value):
           if self.value is None:
               self.value, self.src = float(value), "assumed_agl"
   
       def observe(self, z):
           """Feed one seam-closing estimate; the value is the running median unless a fixed source is set."""
           if z is None or not np.isfinite(z):
               return
           self.samples.append(float(z))
           if not self.fixed:
               self.value, self.src = float(np.median(self.samples)), "sfm_seam"
   
       def stale(self, ground_used, agl):
           """True when a tile rendered with `ground_used` should be re-projected."""
           if self.value is None:
               return False
           if ground_used is None:
               return True
           return abs(self.value - ground_used) > max(self.tol_m, self.tol_frac * abs(agl))
   
       def spread(self):
           if len(self.samples) < 2:
               return None
           s = np.asarray(self.samples)
           return float(1.4826 * np.median(np.abs(s - np.median(s))))
   
       def to_json(self):
           return dict(value=self.value, src=self.src, samples=list(self.samples))
   
       @classmethod
       def from_json(cls, d, **kw):
           g = cls(**kw)
           if d and d.get("src") in cls.FIXED + ("sfm_seam",) and d.get("value") is not None:
               g.value, g.src = float(d["value"]), d["src"]
               g.samples.extend(float(v) for v in d.get("samples", []))
           return g                                          # anything else (e.g. old 'gps_minus_30_assumed') => unknown
   ```
   
   ### 7.3 realtime/config.py::Config
   把 min_overlap 默认值由 0.5 改为 0.2（含义改为两张足迹的面积重叠率），并追加字段：
   ```python
       min_overlap: float = 0.2          # AREA overlap of the two footprints (was 0.5 of the short side)
       # --- scale / ground height -----------------------------------------------------------------
       assumed_agl_m: float = 0.0        # optional planned flight height; 0 = make no assumption
       ground_window: int = 25           # running median over this many pair estimates
       ground_stable_pairs: int = 5      # pairs before the estimate counts as settled
       reproject_tol_m: float = 0.5      # re-render a tile when the ground moved by more than
       reproject_tol_frac: float = 0.01  # max(reproject_tol_m, reproject_tol_frac * AGL)
       reproject_last_n: int = 60        # only the newest unsettled tiles are re-rendered when the ground moves
       max_reproject_per_cycle: int = 3
       # --- pair geometry (relative orientation + two GPS fixes) ----------------------------------
       gps_rel_accuracy_m: float = 0.5   # frame-to-frame GPS noise, not the absolute accuracy
       min_pair_baseline_m: float = 5.0
       max_pair_scale_sigma: float = 0.08
       min_parallax_deg: float = 2.0
       max_abs_tilt_deg: float = 25.0
       max_agl_m: float = 3000.0
       unknown_scale_max_dist_m: float = 400.0
       # --- window reconstruction / backlog -------------------------------------------------------
       backlog_skip_factor: float = 3.0  # lag > factor * max_lag_s: no matching at all; in between: previous frame only
       window_min_shots: int = 3
       window_without_attitude: bool = False
   ```
   （现有字段保持不变：pattern、poll_interval_s、stable_polls、write_timeout_s、gps_accuracy_m=3.0、feature_type="AKAZE"、feature_process_size=1600、feature_min_frames=4000、k_candidates=5、window_size=6、bh_min/target/max=0.2/0.3/0.5、bh_min_rel=0.12、strip_gap_s=20、search_last_n=300、min_rel_inliers=30、max_dyaw_deg=20、max_tilt_deg=10、bias_max_age_s=30、min_agl_m=5、min_ray_depression_deg=10、max_range_factor=6、overlay_max_side=1536、backlog_policy="latest"、max_lag_s=5、publish_prior_first、port=8080。）
   
   ### 7.4 realtime/pose.py 的修改
   (a) 文件顶部新增
   ```python
   from .pair_geometry import seam_closing_ground, seam_error
   
   PRIOR_LIKE = ("waiting_scale", "prior", "prior_bias", "prior_backlog")
   GEOREFERENCED = ("sfm_window", "pair_aligned", "pair_similarity")
   
   
   def is_georeferenced(status):
       """True when the attitude comes from image geometry + GPS, not from a guess or a chain of guesses."""
       return isinstance(status, str) and (status in GEOREFERENCED or status.endswith("_ref"))
   ```
   (b) Rel 数据类追加三个带默认值的字段（放在 angle_deg 之后）：
   ```python
       geom: object = None      # pair_geometry result (dict) or None; never serialised
       b_ref: object = None     # inlier bearings in the reference / new image, (N, 3)
       b_new: object = None
   ```
   (c) prior_pose 的返回改为 `return C, R, (float(C[2] - ground_alt) if ground_alt is not None else 0.0), source`
   (d) 新增 overlap_fraction，重写 select_candidates：
   ```python
   def overlap_fraction(delta_en, yaw_deg, gx, gy):
       """Area overlap of two equal footprints whose centres differ by delta_en (east, north).
   
       gx / gy are the ground sizes along the image x (width) / y (height) axes and yaw is the
       azimuth of the image-up axis, so forward and side overlap use the correct side of the frame.
       """
       y = np.radians(yaw_deg)
       up = np.array([np.sin(y), np.cos(y)])
       right = np.array([np.cos(y), -np.sin(y)])
       ox = max(0.0, 1.0 - abs(float(delta_en @ right)) / max(gx, 1e-6))
       oy = max(0.0, 1.0 - abs(float(delta_en @ up)) / max(gy, 1e-6))
       return ox * oy
   
   
   def select_candidates(new, done, poses, cfg, footprint=None, yaw_deg=None):
       """Keep the nearest capture time, then frames that really overlap.
   
       footprint = (agl, gx, gy) in metres for the CURRENT ground estimate, or None while the scale is
       unknown. With an unknown scale nothing is excluded on the basis of a guessed footprint: the
       nearest frames are matched and the matcher decides. yaw_deg is the image-up azimuth when it is
       trustworthy (aligned neighbour or attitude metadata), else None.
       """
       current = poses[new]
       eligible = [im for im in done[-cfg.search_last_n:] if im != new and im in poses]
       if not eligible or cfg.k_candidates <= 0:
           return []
       # Arrival order need not equal capture order. Ties favor the latest arrival.
       previous = min(reversed(eligible), key=lambda im: abs(poses[im].capture_time - current.capture_time))
       out, scored = [previous], []
       for im in reversed(eligible):
           if im == previous:
               continue
           delta = poses[im].C[:2] - current.C[:2]
           baseline = float(np.linalg.norm(delta))
           if footprint is None:
               if baseline <= cfg.unknown_scale_max_dist_m:
                   scored.append(((1, baseline), im))
               continue
           agl, gx, gy = footprint
           if yaw_deg is None:
               overlap = max(0.0, 1.0 - baseline / max(gx, gy, 1e-6))
           else:
               overlap = overlap_fraction(delta, yaw_deg, gx, gy)
           if overlap < cfg.min_overlap:
               continue
           ratio = baseline / max(agl, 1e-6)
           scored.append(((0 if cfg.bh_min <= ratio <= cfg.bh_max else 1, abs(ratio - cfg.bh_target)), im))
       for _, im in sorted(scored, key=lambda item: item[0]):
           if len(out) >= cfg.k_candidates:
               break
           out.append(im)
       return out
   ```
   (e) pose_ok、pose_delta、_rel_rotation、update_bias 不变。新增门限函数，并把 decide 换成 decide_ex + 兼容包装：
   ```python
   def absolute_pose_ok(C, R, cfg):
       """Gate for a pose that does not lean on the prior attitude: valid rotation, near-nadir."""
       C, R = np.asarray(C), np.asarray(R)
       if C.shape != (3,) or R.shape != (3, 3) or not np.all(np.isfinite(C)) or not np.all(np.isfinite(R)):
           return False
       if not np.allclose(R @ R.T, np.eye(3), atol=1e-5) or not np.isclose(np.linalg.det(R), 1, atol=1e-5):
           return False
       return angle(R[2], [0.0, 0.0, -1.0]) <= cfg.max_abs_tilt_deg
   
   
   def _gate(prior, C, R, cfg):
       # With real attitude metadata the prior is evidence, so keep the conservative comparison.
       # Without it the prior heading/tilt is only "nadir + track direction": comparing against that
       # guess would reject correct solutions (crab angle, hard-mounted tilted camera, first frame).
       return pose_ok(prior, C, R, cfg) if prior.src == "opk" else absolute_pose_ok(C, R, cfg)
   
   
   def decide_ex(prior, win, rel, bias, corrected, cfg, priors=None, now=None):
       """sfm_window -> pair_aligned -> pair_similarity -> relative_chain -> rotation_only -> prior_bias -> prior.
   
       Returns (status, C, R, used_rel). used_rel is the Rel whose matches justify the pose (None for
       prior-like results); the caller uses its inlier bearings for the seam-closing ground estimate.
       """
       now = time.time() if now is None else now
       with_bearings = sorted((r for r in rel if r.b_ref is not None and r.method in ("5_point", "plane_based", "homography")),
                              key=lambda r: r.n_inl, reverse=True)
       if win and _gate(prior, win["C"], win["R_wc"], cfg):
           return "sfm_window", np.asarray(win["C"]), np.asarray(win["R_wc"]), (with_bearings[0] if with_bearings else None)
       # Georeferenced pair: attitude from relative orientation + the two GPS fixes; the position stays on
       # GPS. Prefer the admissible pair closest in capture time: every image is then oriented in the same
       # role (as the NEW image of the pair with its predecessor), so a systematic bias of the relative
       # orientation (e.g. un-modelled lens distortion) cancels between neighbouring tiles.
       priors = {} if priors is None else priors
       def _time_gap(r):
           return abs(priors[r.ref].capture_time - prior.capture_time) if r.ref in priors else float("inf")
       geoms = sorted((r for r in rel if isinstance(r.geom, dict) and r.geom.get("ok")),
                      key=lambda r: (_time_gap(r), -r.n_inl))
       for r in geoms:
           if r.geom.get("solver") == "similarity":
               status, R = "pair_similarity", R_wc_from_ypr(r.geom["yaw_new"], -90.0, 0.0)
           else:
               status, R = "pair_aligned", np.asarray(r.geom["R_wc_new"], dtype=float)
           C = prior.C.copy()
           if _gate(prior, C, R, cfg):
               return status, C, R, r
       usable = sorted((r for r in rel if r.R is not None and r.n_inl >= cfg.min_rel_inliers
                        and r.n_inl / max(r.n_matches, 1) >= getattr(cfg, "min_rel_inlier_ratio", 0.2)),
                       key=lambda r: (r.n_inl, r.n_inl / max(r.n_matches, 1)), reverse=True)
       for r in usable:
           if r.method not in ("5_point", "plane_based") or r.ref not in corrected or r.ref not in priors:
               continue
           R = _rel_rotation(r) @ corrected[r.ref].R
           C = prior.C + corrected[r.ref].C - priors[r.ref].C
           if _gate(prior, C, R, cfg):
               return "relative_chain", C, R, r
       for r in usable:
           if r.method != "rotation_only" or r.ref not in corrected:
               continue
           R = _rel_rotation(r) @ corrected[r.ref].R
           if _gate(prior, prior.C, R, cfg):
               return "rotation_only", prior.C.copy(), R, None
       if bias and 0 <= now - bias.updated_at <= cfg.bias_max_age_s:
           C, R = prior.C + bias.dC, bias.dR @ prior.R
           if _gate(prior, C, R, cfg):
               return "prior_bias", C, R, None
       return "prior", prior.C.copy(), prior.R.copy(), None
   
   
   def decide(prior, win, rel, bias, corrected, cfg, priors=None, now=None):
       """Backward-compatible wrapper: (status, C, R)."""
       return decide_ex(prior, win, rel, bias, corrected, cfg, priors=priors, now=now)[:3]
   
   
   def _pair_ref_rotation(geom):
       if geom.get("solver") == "similarity":
           return R_wc_from_ypr(geom["yaw_ref"], -90.0, 0.0)
       return np.asarray(geom["R_wc_ref"], dtype=float)
   
   
   def settle_pair(status, C, R, used, rels, corrected, priors, statuses, ground, cfg):
       """Bookkeeping after decide_ex() for a georeferenced result. Pure (no I/O), so it is unit-tested.
   
       1. Every matched reference that is not georeferenced yet (still on its prior, or chained from
          one) takes the attitude its own pair implies for it. This is how the first image of a
          flight / of a strip gets a heading and a tilt.
       2. The ground model is fed, for every georeferenced reference, with the height that closes the
          seam between the two poses that are actually going to be rendered.
       3. The seam error against the reference that justified the pose is measured (QA).
       `statuses` maps image name -> last published status. Mutates `corrected` and `ground`.
       Returns dict(realigned={name: new_status}, ground_pairs=[dict], seam=dict|None).
       """
       out = dict(realigned={}, ground_pairs=[], seam=None)
       if status not in GEOREFERENCED:
           return out
       C, R = np.asarray(C, dtype=float), np.asarray(R, dtype=float)
       pairs = [r for r in rels if r.b_ref is not None and r.ref in corrected and isinstance(r.geom, dict) and r.geom.get("ok")]
       for r in pairs:
           if is_georeferenced(statuses.get(r.ref)) or r.ref in out["realigned"] or r.ref not in priors:
               continue
           p, R_ref = priors[r.ref], _pair_ref_rotation(r.geom)
           if _gate(p, p.C, R_ref, cfg):
               corrected[r.ref] = Pose(p.C, R_ref, p.H, p.Gs, p.capture_time, p.src, p.gps_accuracy_m)
               out["realigned"][r.ref] = ("pair_similarity_ref" if r.geom.get("solver") == "similarity"
                                          else "pair_aligned_ref")
       for r in pairs:
           if not is_georeferenced(statuses.get(r.ref)) and r.ref not in out["realigned"]:
               continue                                     # that tile's pose is still a guess
           ref_pose = corrected[r.ref]
           closing = seam_closing_ground(ref_pose.R, ref_pose.C, R, C, r.b_ref, r.b_new)
           if closing is None or closing["n"] < cfg.min_rel_inliers:
               continue
           agl = float(C[2] - closing["ground_alt"])
           if cfg.min_agl_m <= agl <= cfg.max_agl_m:
               ground.observe(closing["ground_alt"])
               out["ground_pairs"].append(dict(ref=r.ref, ground_alt_enu=closing["ground_alt"], agl_m=agl,
                                               n=closing["n"], across_m=closing["across_m"], spread_m=closing["spread_m"]))
       if ground.known and used is not None and used.b_ref is not None and used.ref in corrected:
           ref_pose = corrected[used.ref]
           seam = seam_error(ref_pose.R, ref_pose.C, R, C, ground.value, used.b_ref, used.b_new)
           if seam["n"] > 0:                                # never publish inf/NaN: the state file is JSON
               out["seam"] = dict(ref=used.ref, median_m=seam["median"], p90_m=seam["p90"], n=seam["n"])
       return out
   ```
   
   ### 7.5 realtime/osfm_session.py 的修改
   (a) 顶部 import：`from . import pair_geometry`、`from .ground_model import GroundModel`。
   (b) Session.__init__：删除 self.ground_alt / self.ground_src 两个属性的赋值，改为
   ```python
           # Ground height on the reference ENU U axis. Unknown until a source provides it:
           # --ground-alt, DJI relative altitude, --assumed-agl (provisional) or the image pairs.
           self.ground = GroundModel(cfg.ground_window, cfg.reproject_tol_m, cfg.reproject_tol_frac,
                                     cfg.ground_stable_pairs)
           self._ground_argument = ground_alt      # geographic height from --ground-alt, converted on first ingest
           self.mount = None                       # learned camera-frame offset (Bias.dR), set by the worker
           self.priors, self.exifs, self.cameras, self.focals = {}, {}, {}, {}
           self.track_yaw_ok = {}                  # name -> prior heading really is a flight direction
   ```
   (c) 新增只读属性和方法：
   ```python
       @property
       def ground_alt(self):
           return self.ground.value
   
       @property
       def ground_src(self):
           return self.ground.src
   
       def agl(self, name):
           """Height above the CURRENT ground estimate; None while the scale is unknown."""
           if not self.ground.known:
               return None
           return float(self.priors[name].C[2] - self.ground.value)
   
       def footprint(self, name):
           """(agl, gx, gy): ground size along the image x / y axes; None while the scale is unknown."""
           agl = self.agl(name)
           if agl is None or agl <= 0:
               return None
           d, focal = self.exifs[name], self.focals[name]
           return agl, agl * d["width"] / focal, agl * d["height"] / focal
   
       def _init_ground(self, g, relative, center):
           """First available source wins; called for every image until the ground is known."""
           if self.ground.known:
               return
           if self._ground_argument is not None:
               # CLI altitude is geographic; the intersection plane uses reference ENU U.
               self.ground.set_fixed(self.reference.to_topocentric(
                   self.reference.lat, self.reference.lon, self._ground_argument)[2], "argument_enu")
           elif relative is not None:
               self.ground.set_fixed(self.reference.to_topocentric(
                   g["latitude"], g["longitude"], g["altitude"] - relative)[2], "absolute_minus_relative")
           elif self.cfg.assumed_agl_m > 0:
               self.ground.set_assumed(center[2] - self.cfg.assumed_agl_m)
           # Otherwise the ground stays unknown until an image pair provides it. Never invent a height.
   ```
   (d) Session.ingest：把 RC1 那一整段（`if self.ground_alt is None: ... elif self.ground_src == "argument": ...`）替换为一行 `self._init_ground(g, d.get("relative_altitude"), center)`；无姿态分支记录航迹方向是否可信：
   ```python
               yaw, track = 0.0, False
               if self.priors:
                   previous = min(self.priors.values(), key=lambda p: abs(p.capture_time - shot_time))
                   movement = center[:2] - previous.C[:2]
                   if shot_time < previous.capture_time:
                       movement = -movement
                   if np.linalg.norm(movement) > 0.1:
                       yaw = np.degrees(np.arctan2(movement[0], movement[1]))
                       # Across a strip change the "movement" is the jump between strips, not a heading.
                       track = abs(previous.capture_time - shot_time) <= self.cfg.strip_gap_s
                   else:
                       from .pose import ypr_from_R_wc
                       yaw = ypr_from_R_wc(previous.R)[0]
               rotation, src = R_wc_from_ypr(yaw, -90, 0), "nadir_assumed"
               self.track_yaw_ok[name] = track
   ```
   高度：`height = float(center[2] - self.ground.value) if self.ground.known else 0.0   # 0 = unknown`；末尾 `self.priors[name], self.exifs[name], self.focals[name] = prior, d, focal`。
   (e) 新增 Session._georeference_pair：
   ```python
       def _georeference_pair(self, rel, ref, name, p1, p2, cam1, cam2, inliers):
           """Scale, ground height and absolute attitude of one pair (see pair_geometry.py)."""
           index = np.asarray(inliers, dtype=np.int64).reshape(-1)
           if rel.R is None or len(index) < self.cfg.min_rel_inliers:
               index = np.arange(len(p1))          # two-view solver failed: the plane-induced candidates use all matches
           rel.b_ref = np.asarray(cam1.pixel_bearing_many(p1[index]), dtype=float)
           rel.b_new = np.asarray(cam2.pixel_bearing_many(p2[index]), dtype=float)
           prior_ref, prior_new = self.priors[ref], self.priors[name]
           R_ref, R_new = prior_ref.R, prior_new.R
           if self.mount is not None:              # priors corrected by the learned mount offset
               R_ref, R_new = self.mount @ R_ref, self.mount @ R_new
           attitude = prior_ref.src == "opk" and prior_new.src == "opk"
           options = {key: getattr(self.cfg, key) for key in (
               "gps_rel_accuracy_m", "min_pair_baseline_m", "max_pair_scale_sigma", "min_parallax_deg",
               "min_agl_m", "max_agl_m")}
           geom = pair_geometry.estimate_pair_geometry(
               rel.b_ref, rel.b_new, rel.R, rel.t, prior_ref.C, prior_new.C, options,
               up_ref_prior=R_ref @ np.array([0.0, 0.0, 1.0]) if attitude else None,
               R_rel_expected=R_new @ R_ref.T)
           if not geom["ok"]:
               self.last_errors.append(f"pair {ref}: {geom['reason']}")
               geom = pair_geometry.similarity_geometry(rel.b_ref, rel.b_new, prior_ref.C, prior_new.C, options)
           if geom["ok"]:
               if geom["solver"] == "homography":  # ODM's two-view answer was not admissible on this flat scene
                   rel.R, rel.method = geom["R_rel"], "homography"
               rel.geom = geom
   ```
   (f) Session.orient(self, name, yaw_hint=None, max_candidates=None)：
   ```python
           candidates = select_candidates(name, self.done, self.priors, self.cfg,
                                          footprint=self.footprint(name), yaw_deg=yaw_hint)
           if max_candidates:
               candidates = candidates[:max_candidates]
           ...
                       baseline = float(np.linalg.norm(self.priors[ref].C[:2] - self.priors[name].C[:2]))
                       agl = self.agl(name)
                       # B/H needs a height. While the scale is unknown decide on the metric baseline alone.
                       general = baseline >= self.cfg.min_pair_baseline_m and (
                           agl is None or baseline / max(agl, 1e-6) >= self.cfg.bh_min_rel)
                       if general:
                           R, t, inliers, report = self.reconstruction.two_view_reconstruction_general(...)   # 原调用不变
                           method = report.get("method", "failed") if R is not None else "failed"
                       else:
                           R, inliers = self.reconstruction.two_view_reconstruction_rotation_only(...)       # 原调用不变
                           t, method = None, "rotation_only"
                       ...（diagnostic 计算不变）
                       rel = Rel(ref, len(matches), len(inliers), method, R, t, diagnostic)
                       if general:
                           self._georeference_pair(rel, ref, name, p1, p2, cam1, cam2, inliers)
                       rels.append(rel)
           ...
               # A two-image window adds nothing to the pair solution above, and OpenSfM only bootstraps from
               # pairs where >= 30 % of the matches are NOT explained by a pure rotation; narrow lenses over
               # flat ground never pass that test. Without attitude metadata its alignment also assumes a
               # perfectly nadir camera, which would disagree with the pair-based tiles.
               attitude = self.priors[name].src == "opk"
               if (not max_candidates and len(window) >= self.cfg.window_min_shots
                       and (attitude or self.cfg.window_without_attitude) and span >= 1.0
                       and any(r.method in ("5_point", "plane_based") and r.n_inl >= self.cfg.min_rel_inliers for r in rels)):
                   ...（窗口重建代码不变）
   ```
   （原来用 `bh = baseline / max(self.priors[name].H, 1e-6)` 和 `bh >= bh_min_rel` 判断走哪种解法，现在改成上面的 `general`。）
   
   ### 7.6 realtime/live_mosaic.py 的修改
   (a) parser()：--ground-alt 加 help“地面高程（米，与照片 GPS 高度同一基准）；给定后不再自动估计”；新增
   ```python
       p.add_argument("--assumed-agl", type=float, default=0.0,
                      help="计划航高（米，相对地面）。只在影像推算出地面高程之前临时使用；不给则先不贴图")
   ```
   main() 里在构造 cfg 之后：--ground-alt 与 --assumed-agl 同时给 → 报错；负值 → 报错；`cfg.assumed_agl_m = float(args.assumed_agl)`。
   (b) restore_work(state, sfm, work, watcher, tiles, order)：对每条恢复的记录登记贴图状态（其余逻辑不变，`record = copy.deepcopy(saved)` 提到 if 之外）：
   ```python
               record = copy.deepcopy(saved)
               drawn = bool(saved.get("png"))
               status = saved.get("status", "prior")
               tiles[name] = dict(record=record, prior=prior, focal=focal, path=path,
                                  initial=(corrected[name], "prior" if status == "waiting_scale" else status),
                                  pose_status="prior" if status == "waiting_scale" else status,
                                  drawn=corrected[name] if drawn else None,
                                  ground_used=saved.get("ground_alt_enu") if drawn else None,
                                  settled=drawn and bool(saved.get("ground_settled")))
               order.append(name)
   ```
   (c) run()：import 改为 `from .ground_model import GroundModel`、`from .pose import (Pose, ypr_from_R_wc, pose_delta, decide_ex, settle_pair, update_bias, rotation_angle, PRIOR_LIKE)`；恢复 session 时加一条检查：
   ```python
           if original.get("ground_src") == "gps_minus_30_assumed":
               raise ValueError("该 session 由旧版本生成：地面高程是“首张 GPS 高度减 30 米”的假设值，贴图尺度不可信。请新建 session 重新处理")
   ```
   (d) worker() 开头：
   ```python
               sfm = Session(work / "opensfm", cfg, args.ground_alt)
               if args.resume and original.get("ground_model"):
                   restored = GroundModel.from_json(original["ground_model"], window=cfg.ground_window,
                                                    tol_m=cfg.reproject_tol_m, tol_frac=cfg.reproject_tol_frac,
                                                    stable_pairs=cfg.ground_stable_pairs)
                   if restored.known:
                       sfm.ground = restored
               elif args.resume and original.get("ground_src") in GroundModel.FIXED:
                   sfm.ground.set_fixed(original["ground_alt_enu"], original["ground_src"])
               # name -> dict(record, prior, focal, path,
               #              initial=(Pose, status) shown before orientation, pose_status=status of corrected[name],
               #              drawn=Pose of the PNG on disk or None, ground_used, settled)
               tiles, order = {}, []
               redraw = deque()                 # tiles to (re)draw whatever their age: new attitude / never drawn
               corrected, jobs = restore_work(state, sfm, work, watcher, tiles, order)
               redraw.extend(name for name in order if not tiles[name]["record"].get("png"))
               state.set_runtime(ground_src=sfm.ground_src, ground_alt_enu=sfm.ground_alt)
               bias = None
               retired = []
               ready.set()
   
               def save_session():
                   original.update(ground_alt=args.ground_alt, ground_alt_enu=sfm.ground.value,
                                   ground_src=sfm.ground.src, ground_model=sfm.ground.to_json(), config=asdict(cfg))
                   temporary = options_path.with_suffix(".tmp")
                   temporary.write_text(json.dumps(original, indent=2), encoding="utf-8")
                   os.replace(str(temporary), str(options_path))
                   state.set_runtime(ground_src=sfm.ground.src, ground_alt_enu=sfm.ground.value,
                                     ground_pairs=len(sfm.ground.samples), ground_spread_m=sfm.ground.spread())
   ```
   (e) render()：record.update(...) 里追加 `ground_alt_enu=float(sfm.ground.value), ground_src=sfm.ground.src, ground_settled=bool(sfm.ground.reliable), agl_m=float(C[2] - sfm.ground.value)`。
   (f) 新增的内部函数：
   ```python
               def publish_tile(name, draw=True):
                   """Publish the current pose of one image; draw it when the ground height is known."""
                   tile = tiles[name]
                   record, pose = tile["record"], corrected[name]
                   previous_png, previous_rev = record.get("png"), record.get("rev", 0)
                   record["rev"] = previous_rev + 1
                   if draw and sfm.ground.known:
                       try:
                           render(record, name, tile["prior"], pose.C, pose.R, tile["focal"], tile["path"])
                       except Exception:
                           record["rev"] = previous_rev          # nothing was published under the new number
                           raise
                       tile.update(drawn=pose, ground_used=sfm.ground.value, settled=sfm.ground.reliable)
                       if name in redraw:
                           redraw.remove(name)
                   # A guessed pose without a picture is shown as "waiting", whatever the guess is called.
                   waiting = not record.get("png") and tile["pose_status"] in PRIOR_LIKE
                   record["status"] = "waiting_scale" if waiting else tile["pose_status"]
                   state.publish(record)
                   # Allow in-flight browsers time to fetch the preceding revision.
                   if previous_png and previous_png != record.get("png"):
                       retired.append((time.monotonic()+30, output / "overlays" / Path(previous_png).name))
   
               def reproject_stale(limit):
                   """(Re)draw at most `limit` tiles and return how many were drawn.
   
                   First the tiles queued in `redraw` (attitude changed, or never drawn because the scale was
                   unknown), then the newest tiles that were drawn before the ground estimate had settled and
                   whose height is now out of date. Tiles drawn with a settled estimate keep their own height:
                   over slowly changing terrain the running median follows the aircraft.
                   """
                   if not sfm.ground.known:
                       return 0
                   drawn = 0
                   for name in list(redraw) + list(reversed(order[-cfg.reproject_last_n:])):
                       if drawn >= limit:
                           break
                       tile, forced = tiles.get(name), name in redraw
                       if forced:
                           redraw.remove(name)
                       if tile is None:
                           continue
                       agl = float(corrected[name].C[2] - sfm.ground.value)
                       if not forced and (tile["settled"] or not sfm.ground.stale(tile["ground_used"], agl)):
                           continue
                       try:
                           publish_tile(name)
                       except FootprintError as exc:
                           # Not retried until the ground moves again.
                           tile["ground_used"], tile["settled"] = sfm.ground.value, sfm.ground.reliable
                           tile["record"]["msg"] = tile["record"].get("msg", "") + "; 重投影失败: " + str(exc)
                       drawn += 1
                   return drawn
   
               def heading_hint(prior):
                   """Image-up azimuth of the georeferenced frame nearest in time; None before the first one."""
                   best = None
                   for other in order[-20:]:
                       if tiles[other]["pose_status"] in PRIOR_LIKE:
                           continue
                       gap = abs(corrected[other].capture_time - prior.capture_time)
                       if best is None or gap < best[0]:
                           best = (gap, other)
                   return None if best is None else float(ypr_from_R_wc(corrected[best[1]].R)[0])
   
               def same_pose(a, b):
                   return (a is not None and float(np.linalg.norm(a.C - b.C)) < 0.01
                           and rotation_angle(a.R @ b.R.T) < 0.02)
   
               def usable_bias(name, prior):
                   """The learned offset only means something on top of a real attitude or a real flight direction."""
                   return bias if prior.src == "opk" or sfm.track_yaw_ok.get(name) else None
   
               def pair_summary(geom):
                   if not isinstance(geom, dict) or not geom.get("ok"):
                       return {}
                   keys = ("solver", "up_src", "agl_new", "baseline_m", "scale_sigma", "tilt_new_deg",
                           "plane_inlier_ratio", "parallax_deg")
                   return {"geom": {key: geom[key] for key in keys if key in geom}}
   ```
   (g) 入库分支（`if not incoming.empty():` 里 try 块的主体；`name = None` 放在 try 之前，except 里若 name 已赋值则 `tiles.pop(name, None); corrected.pop(name, None)` 并从 redraw 移除）：
   ```python
                           path = copy_event(event, work / "images")
                           name, d, prior, focal = sfm.ingest(path, event.capture_time)
                           if sfm.ground.src != original.get("ground_src"):
                               save_session()
                           record["pose_prior"] = pose_record(prior, prior.C, prior.R)
                           if prior.src == "nadir_assumed":
                               record["msg"] = "无姿态元数据：先按垂直向下、图像上方朝航向显示，随后由相对定向和 GPS 基线求姿态"
                           initial, status0 = prior, "prior"
                           if prior.src != "opk":
                               # No attitude metadata: start from the camera-to-track offset learned from the
                               # frames already georeferenced (mount tilt, image-up direction, crab angle).
                               status0, C0, R0, _ = decide_ex(prior, None, [], usable_bias(name, prior), corrected, cfg,
                                                              priors=sfm.priors)
                               initial = Pose(C0, R0, prior.H, prior.Gs, prior.capture_time, prior.src, prior.gps_accuracy_m)
                           record["status"] = status0
                           corrected[name] = initial
                           tiles[name] = dict(record=record, prior=prior, focal=focal, path=path,
                                              initial=(initial, status0), pose_status=status0, drawn=None,
                                              ground_used=None, settled=False)
                           if sfm.ground.known:
                               render(record, name, prior, initial.C, initial.R, focal, path)
                               tiles[name].update(drawn=initial, ground_used=sfm.ground.value, settled=sfm.ground.reliable)
                               if sfm.ground.src == "assumed_agl":
                                   record["msg"] += "；地面高程暂按 --assumed-agl，影像推算出结果后自动更新"
                           else:
                               # No height source yet: publish without a picture instead of inventing a scale.
                               record["status"] = "waiting_scale"
                               record["msg"] += "；地面高程未知，等第一对重叠影像推算出尺度后再贴图"
                               redraw.append(name)
                           record["prior_latency_s"] = time.time() - event.arrival_time
                           record["lag_s"] = record["prior_latency_s"]
                           state.publish(record)
                           order.append(name)
                           jobs.append((record, name, prior, focal, path))
   ```
   (h) 定向分支（`if jobs:` 整段，替换原来的 try/except 和其后的发布、回收 _r0.png 代码）：
   ```python
                   if jobs:
                       record, name, prior, focal, path = jobs.popleft()
                       prior_record = copy.deepcopy(record)
                       start = time.perf_counter()
                       state.set_runtime(busy=True, queue_length=incoming.qsize()+len(jobs))
                       try:
                           lag = time.time() - record.get("resumed_at", record["arrival_time"])
                           win, rels, used = None, [], None
                           behind = cfg.backlog_policy == "latest" and lag > cfg.max_lag_s
                           # Until the scale is reliable every frame is oriented: without it nothing can be drawn.
                           if behind and lag > cfg.backlog_skip_factor * cfg.max_lag_s and sfm.ground.reliable:
                               # Hopelessly behind: no matching. Skipped frames are not references afterwards.
                               status, C, R, used = decide_ex(prior, None, [], usable_bias(name, prior), corrected, cfg,
                                                              priors=sfm.priors)
                               if status == "prior":
                                   status = "prior_backlog"
                               record["msg"] += "；积压：跳过匹配"
                           else:
                               # Moderately behind: match the previous frame only. With < 50 % forward overlap
                               # skipping a frame would break the chain, because only neighbours overlap.
                               win, rels, timings = sfm.orient(name, yaw_hint=heading_hint(prior),
                                                               max_candidates=1 if behind else None)
                               record["timing_ms"].update(timings)
                               if sfm.last_errors:
                                   record["msg"] += "; " + "; ".join(sfm.last_errors)
                               record["rel"] = [dict(ref=r.ref, n_matches=r.n_matches, n_inl=r.n_inl, method=r.method,
                                                     angle_deg=r.angle_deg, **pair_summary(r.geom)) for r in rels]
                               status, C, R, used = decide_ex(prior, win, rels, usable_bias(name, prior), corrected, cfg,
                                                              priors=sfm.priors)
                               if win and status != "sfm_window":
                                   record["msg"] += "；窗口解超出门限，已降级"
                           tile = tiles[name]
                           corrected[name] = Pose(C, R, prior.H, prior.Gs, prior.capture_time, prior.src, prior.gps_accuracy_m)
                           statuses = {other: item["pose_status"] for other, item in tiles.items()}
                           settled = settle_pair(status, C, R, used, rels, corrected, sfm.priors, statuses, sfm.ground, cfg)
                           for ref, ref_status in settled["realigned"].items():
                               if ref in tiles:                          # re-draw with the attitude it just received
                                   tiles[ref]["pose_status"] = ref_status
                                   tiles[ref]["record"]["complete"] = True
                                   if ref not in redraw:
                                       redraw.append(ref)
                           if settled["ground_pairs"]:
                               record["ground_pairs"] = settled["ground_pairs"]
                               save_session()
                           if settled["seam"]:
                               record["seam"] = settled["seam"]
                           tile["pose_status"] = status
                           record["complete"] = True
                           record["timing_ms"]["sfm_total"] = (time.perf_counter() - start) * 1000
                           record["lag_s"] = time.time() - record["arrival_time"]
                           if prior.src == "opk":
                               learn = status in ("sfm_window", "pair_aligned", "relative_chain")
                           else:
                               # Camera-to-track offset: only from georeferenced frames whose prior heading is a
                               # real flight direction (not the first frame of a flight or of a strip).
                               learn = status in ("sfm_window", "pair_aligned") and bool(sfm.track_yaw_ok.get(name))
                           if learn:
                               bias = update_bias(bias, prior, C, R)
                               sfm.mount = bias.dR
                           # Publishing is the last step: a failure before it leaves the previous revision untouched.
                           agl = float(C[2] - sfm.ground.value) if sfm.ground.known else 0.0
                           publish_tile(name, draw=not same_pose(tile["drawn"], corrected[name])
                                        or sfm.ground.stale(tile["ground_used"], agl))
                           if not record.get("png") and name not in redraw:
                               redraw.append(name)                       # drawn as soon as the scale is known
                       except Exception as exc:
                           # Keep what was on screen before this job: the pose shown at ingest and its picture.
                           timings = record["timing_ms"]
                           record = prior_record
                           record["timing_ms"].update(timings)
                           tile = tiles[name]
                           corrected[name], tile["pose_status"] = tile["initial"]
                           record.update(status=tile["pose_status"] if record.get("png") else "waiting_scale",
                                         rev=record.get("rev", 0) + 1, complete=True,
                                         msg=record["msg"] + "; SfM: " + str(exc))
                           record["timing_ms"]["sfm_total"] = (time.perf_counter() - start) * 1000
                           record["lag_s"] = time.time() - record["arrival_time"]
                           tile["record"] = record
                           if not same_pose(tile["drawn"], corrected[name]) and name not in redraw:
                               redraw.append(name)                       # also covers "never drawn"
                           state.publish(record)
                           LOG.exception("SfM 失败，保留先验 %s", name)
                       state.set_runtime(last_timing_ms=record["timing_ms"], lag_s=record["lag_s"])
                       LOG.info("%s %s lag=%.2fs", record["id"], record["status"], record["lag_s"])
                       reproject_stale(cfg.max_reproject_per_cycle)
                   elif not reproject_stale(cfg.max_reproject_per_cycle):
                       state.set_runtime(busy=False, queue_length=0)
                       stop.wait(.05)
   ```
   
   ### 7.7 测试（新增，放到本机现有测试目录，import 路径按本机调整）
   (a) tests/synthetic.py（完整）
   ```python
   """Synthetic near-nadir flights for geometry tests (numpy only; no OpenSfM, no image files)."""
   import numpy as np
   
   from realtime.pose import R_wc_from_ypr
   
   TX, TY, F_PX = 0.45, 0.30, 2653.3          # 40 mm lens on a 36 x 24 mm sensor, 2388 x 1592 px image
   
   
   def bearings(x):
       h = np.column_stack([x, np.ones(len(x))])
       return h / np.linalg.norm(h, axis=1, keepdims=True)
   
   
   class Flight:
       """Strips of `m` shots flown in alternating directions over flat ground with a little relief.
   
       The camera is fixed to the airframe: image-up points along the heading (+crab) and the mount is
       pitched by `mount_pitch` degrees. GPS positions carry Gaussian noise; there is no attitude metadata.
       """
   
       def __init__(self, seed=0, strips=1, m=7, spacing=42.0, side=60.0, alt=139.0, ground=13.0, mount_pitch=0.0,
                    crab=2.0, jitter=0.3, gps_sigma=0.3, gps_sigma_z=0.4, relief_frac=0.15, px_noise=0.5):
           rng = np.random.default_rng(seed)
           self.rng, self.ground = rng, ground
           self.names, C, self.R, self.t = [], [], [], []
           for s in range(strips):
               az = 90.0 if s % 2 == 0 else 270.0
               for i in range(m):
                   x = spacing * i if s % 2 == 0 else spacing * (m - 1 - i)
                   self.names.append("abcdefgh"[s] + str(i))
                   C.append([x, side * s, alt + rng.normal(0, 0.3)])
                   self.R.append(R_wc_from_ypr(az + crab + rng.normal(0, jitter), -90 + mount_pitch + rng.normal(0, jitter),
                                               rng.normal(0, jitter)))
                   self.t.append(2.0 * (s * (m + 10) + i))
           self.C = np.array(C)
           self.G = self.C + np.column_stack([rng.normal(0, gps_sigma, (len(C), 2)), rng.normal(0, gps_sigma_z, len(C))])
           n = 5000 * len(C)
           P = np.column_stack([rng.uniform(-150, spacing * m + 150, n), rng.uniform(-150, side * (strips - 1) + 150, n),
                                np.full(n, ground)])
           high = rng.random(n) < relief_frac
           P[high, 2] += rng.uniform(1.0, 8.0, high.sum())
           self.obs = []
           for i in range(len(C)):
               Xc = (P - self.C[i]) @ self.R[i].T
               x = Xc[:, :2] / Xc[:, 2:3]
               vis = (Xc[:, 2] > 0) & (np.abs(x[:, 0]) < TX) & (np.abs(x[:, 1]) < TY)
               self.obs.append((x + rng.normal(0, px_noise / F_PX, x.shape), vis))
   
       def match(self, i, j, cap=250):
           """Bearings of the points seen in both images (ref = i, new = j)."""
           idx = np.nonzero(self.obs[i][1] & self.obs[j][1])[0]
           if len(idx) > cap:
               idx = self.rng.choice(idx, cap, replace=False)
           return bearings(self.obs[i][0][idx]), bearings(self.obs[j][0][idx])
   
       def relative(self, i, j):
           """What two_view_reconstruction_general(ref=i, new=j) should return: x_new = R @ x_ref + t, |t| = 1."""
           R = self.R[j] @ self.R[i].T
           t = self.R[j] @ (self.C[i] - self.C[j])
           return R, t / np.linalg.norm(t)
   ```
   (b) tests/test_pair_geometry.py（完整）
   ```python
   import unittest
   
   import numpy as np
   
   from realtime import pair_geometry as pg
   from realtime.pose import ypr_from_R_wc, wrap180, rotation_angle
   from realtime.tests.synthetic import Flight
   
   
   def rot_err(Ra, Rb):
       return rotation_angle(np.asarray(Ra) @ np.asarray(Rb).T)
   
   
   class PairGeometryTest(unittest.TestCase):
       def test_scale_heading_and_tilt(self):
           for seed, kw in enumerate([dict(), dict(mount_pitch=7.0, crab=-5.0), dict(mount_pitch=-6.0), dict(relief_frac=0.0, crab=4.0)]):
               fl = Flight(seed, m=2, gps_sigma=0.0, gps_sigma_z=0.0, **kw)
               b_ref, b_new = fl.match(0, 1)
               R, t = fl.relative(0, 1)
               g = pg.estimate_pair_geometry(b_ref, b_new, R, t, fl.G[0], fl.G[1])
               self.assertTrue(g["ok"], g.get("reason"))
               self.assertEqual(g["up_src"], "ground_plane")
               self.assertAlmostEqual(g["agl_new"] / (fl.C[1][2] - fl.ground), 1.0, delta=0.01)
               self.assertLess(rot_err(g["R_wc_ref"], fl.R[0]), 0.3)
               self.assertLess(rot_err(g["R_wc_new"], fl.R[1]), 0.3)
               closing = pg.seam_closing_ground(g["R_wc_ref"], fl.G[0], g["R_wc_new"], fl.G[1], b_ref, b_new)
               self.assertAlmostEqual(closing["ground_alt"], fl.ground, delta=1.0)
               seam = pg.seam_error(g["R_wc_ref"], fl.G[0], g["R_wc_new"], fl.G[1], closing["ground_alt"], b_ref, b_new)
               self.assertLess(seam["median"], 0.3)
   
       def test_gps_noise_budget(self):
           errs = []
           for seed in range(20):
               fl = Flight(100 + seed, m=2, gps_sigma=0.3)
               b_ref, b_new = fl.match(0, 1)
               g = pg.estimate_pair_geometry(b_ref, b_new, *fl.relative(0, 1), fl.G[0], fl.G[1])
               self.assertTrue(g["ok"], g.get("reason"))
               errs.append(abs(g["agl_new"] / (fl.C[1][2] - fl.ground) - 1.0))
           self.assertLess(np.median(errs), 0.02)             # ~ sqrt(2) * 0.3 m / 42 m
   
       def test_planar_twin_is_not_used(self):
           fl = Flight(7, m=2, relief_frac=0.0, gps_sigma=0.0, gps_sigma_z=0.0)
           b_ref, b_new = fl.match(0, 1)
           R_true, _ = fl.relative(0, 1)
           twins = pg.homography_candidates(b_ref, b_new)
           self.assertGreaterEqual(len(twins), 2)
           wrong = max(twins, key=lambda c: rot_err(c[0], R_true))
           self.assertGreater(rot_err(wrong[0], R_true), 5.0)
           g = pg.estimate_pair_geometry(b_ref, b_new, wrong[0], wrong[1], fl.G[0], fl.G[1])
           self.assertTrue(g["ok"], g.get("reason"))
           self.assertEqual(g["solver"], "homography")
           self.assertAlmostEqual(g["agl_new"] / (fl.C[1][2] - fl.ground), 1.0, delta=0.02)
           g = pg.estimate_pair_geometry(b_ref, b_new, None, None, fl.G[0], fl.G[1])      # two-view solver failed
           self.assertTrue(g["ok"], g.get("reason"))
   
       def test_degenerate_pairs_are_rejected(self):
           fl = Flight(3, m=2, spacing=3.0)
           b_ref, b_new = fl.match(0, 1)
           g = pg.estimate_pair_geometry(b_ref, b_new, *fl.relative(0, 1), fl.G[0], fl.G[1])
           self.assertFalse(g["ok"])
           self.assertEqual(g["reason"], "short_baseline")
           fl = Flight(4, m=2, spacing=8.0)                     # sqrt(2) * 0.5 / 8 > 0.08
           b_ref, b_new = fl.match(0, 1)
           g = pg.estimate_pair_geometry(b_ref, b_new, *fl.relative(0, 1), fl.C[0], fl.C[1])
           self.assertEqual(g["reason"], "scale_uncertain")
           fl = Flight(5, m=2)
           b_ref, b_new = fl.match(0, 1)
           R, _ = fl.relative(0, 1)
           g = pg.estimate_pair_geometry(b_ref, b_new, R, np.array([0.0, 0.0, 1.0]), fl.G[0], fl.G[1], dict(max_rel_tilt_dev_deg=0.0))
           self.assertFalse(g["ok"])                            # nothing admissible -> caller falls back
   
       def test_opposite_strips_with_tilted_fixed_camera(self):
           fl = Flight(9, strips=2, m=4, mount_pitch=7.0, gps_sigma=0.0, gps_sigma_z=0.0)
           i, j = 3, 4                                          # last shot of strip a, first of strip b (same x)
           b_ref, b_new = fl.match(i, j)
           g = pg.estimate_pair_geometry(b_ref, b_new, *fl.relative(i, j), fl.G[i], fl.G[j])
           self.assertTrue(g["ok"], g.get("reason"))            # optical axes differ by ~14 deg here
           self.assertLess(rot_err(g["R_wc_new"], fl.R[j]), 0.5)
   
       def test_similarity_fallback_heading_in_all_quadrants(self):
           for seed in range(4):
               fl = Flight(20 + seed, m=2, crab=3.0, jitter=0.0, relief_frac=0.0, gps_sigma=0.0, gps_sigma_z=0.0)
               # rotate the whole problem about the vertical so that the track points into each quadrant
               a = np.radians(5.0 + 90.0 * seed)
               Q = np.array([[np.cos(a), np.sin(a), 0], [-np.sin(a), np.cos(a), 0], [0, 0, 1]])   # clockwise by a
               G = fl.G @ Q.T
               R_new = fl.R[1] @ Q.T
               b_ref, b_new = fl.match(0, 1)
               g = pg.similarity_geometry(b_ref, b_new, G[0], G[1])
               self.assertTrue(g["ok"], g.get("reason"))
               self.assertLess(abs(wrap180(g["yaw_new"] - ypr_from_R_wc(R_new)[0])), 0.5)
               self.assertAlmostEqual(g["agl_ref"] / (fl.C[0][2] - fl.ground), 1.0, delta=0.01)
   
   
   if __name__ == "__main__":
       unittest.main()
   ```
   (c) tests/test_flow.py（3 项，完整代码在 realtime_fix_reference.zip）：用 Flight(seed, strips=2, m=7, mount_pitch=6.0, crab=3.0)，按 live_mosaic 的顺序逐张调用 select_candidates → estimate_pair_geometry → decide_ex → settle_pair（先验 = 正下视 + 航迹方向，H=0），断言：ground.src == "sfm_seam"；地面误差 < 3% 航高；没有任何帧停留在 PRIOR_LIKE；所有帧（含两条航带的首帧）姿态误差 < 3°；同航带相邻接缝中位 < 1.0 m、跨航带 < 1.5 m；对照项：旧逻辑（正下视 + 航迹方向 + 完全正确的地面）跨航带接缝 > 10 m；Flight(5, strips=1, m=3) 的首张状态为 pair_aligned_ref。若参考目录不存在，按此描述自行实现，不得放松这些阈值。
   (d) tests/test_worker_flow.py（9 项，完整代码在 realtime_fix_reference.zip）：用 unittest.mock.patch.dict(sys.modules, …) 把 realtime.footprint、realtime.state、realtime.watcher、realtime.server、output.img2kml 换成桩，把 osfm_session.Session 换成不调用 OpenSfM 的子类（重写 __init__/ingest/orient，复用真实的 _init_ground/agl/footprint/_georeference_pair），把 live_mosaic.ROOT 指到临时目录，然后调用真实的 live_mosaic.run()；桩 State 用 json.dumps(record, allow_nan=False) 保证发布内容是合法 JSON。测试项：无高度无姿态（全部贴出、状态只有 pair_aligned / pair_aligned_ref、ground_src=sfm_seam、地面误差 < 3%、姿态 < 3°、按发布位姿量的接缝中位 < 1.5 m、首条记录是无 PNG 的 waiting_scale、所有带 PNG 的发布 ground_src 都是 sfm_seam 且航高在 126±8 m、rev 严格递增、session.json 里有 ground_model 且样本 ≥ 5）；--assumed-agl 是临时值；--ground-alt 永不被覆盖；--ground-alt 0（GPS 高度当航高）接缝 > 3 m；恢复 session 保留地面模型；旧 session（gps_minus_30_assumed）拒绝恢复；lag 8 s 时每帧只匹配 1 对且结果不变；lag 100 s 时跳过的帧为 prior_bias 且姿态 < 3°；相机朝后 / 朝侧安装（crab=183 / 93）仍然对齐。
   
   ### 参考：沙盒验证结果（用于判断真实数据结果是否合理）
   - worker 循环端到端（合成两条反向航带各 7 张，航高 126 m、间距 42 m、旁向 60 m、固定俯仰 6° 偏航 3°、GPS 噪声 0.3 m、无姿态无相对高度）：14/14 贴出；pair_aligned ×13 + pair_aligned_ref ×1；地面 13.33 m（真值 13.0）；姿态误差中位 0.35°、最大 0.97°；按实际发布的位姿量接缝：航向中位 0.75 m（最大 1.20），旁向中位 0.54 m（最大 0.86）。
   - --ground-alt 0（GPS 高度当航高）：航向 4.58 m，旁向 6.37 m；--ground-alt 13（真值）：0.74 / 0.46 m；--assumed-agl 100：先按 100 m 贴，随后自动重贴到 124→126 m，最终 0.76 / 0.53 m。
   - 旧逻辑对照：即使给完全正确的地面高程，相机固定俯仰 0°/3°/7° 时相邻航带接缝 2.4 / 15.8 / 33.7 m。
   - 单对精度（GPS 噪声 0.3 m，B = 42 m）：航高误差中位约 0.7%（p95 约 2%），航向 0.3°（p95 1.1°）；每对几何计算 13–21 ms。
   ````

   ------

   ## 核实结果

   **1. 相机（赛尔 ShareUAV 6100 系列）：基本符合，有两处需要注意。**

   - 多个经销商页面和赛尔官方博客都写明：6100 系列为 6100 万像素全画幅背照式传感器，40 mm 定焦（可换 56 mm）。

   - 6100 SDK 的经销商页面写的是 Sony IMX455、像元 3.76 µm；SHARE 6100X 的规格书写的是 9552 × 6368、3.76 µm、36×24 mm。

   - 不一致之处

     ：

     - 6100 X-Port 的 V2.2 手册给的是 9504 × 6336 px、传感器 35.7 × 23.8 mm，多家经销商也写 35.7 × 23.8 mm。用户照片 2388 × 1592 正好是 9552 × 6368 的 1/4，说明这台相机更接近 6100X 的规格。
     - 我没有查到任何资料把 EXIF 型号字符串 `S6100_X_40` 对应到某个具体型号。
     - 如果传感器宽度是 35.7 mm，焦距应为约 2675.6 px，而不是 2653.3 px，差约 0.8%。这对本方案基本没有影响：航高由 GPS 基线定尺度，焦距误差会按比例同时进入航高和“足迹 = 航高 × 宽度 / 焦距”，两者大部分抵消。Prompt 里没有改这个数字。

   - **安装方式**：X-Port 标配三轴云台，手册写了可以拆掉云台，用 J30J-15P 线缆和机身底部四个螺孔硬连接到固定翼或垂起平台。所以这台相机可能在云台上，也可能是硬连接，必须问用户。方案不依赖这一点：无姿态相机只检查倾斜 ≤ 25°，安装偏置靠学习得到。

   - POS 文件

     ：相机有独立的 POS 卡槽（TF 卡，盘符名 “GPS”），用赛尔航测管家（Share Data Manager）导出，手册要求核对照片与 POS 是否一一对应。屏幕上的 RTK 状态码为 16 单点 / 34 浮点 / 50 固定。

     - **没查到** 6100 的 POS 文件具体有哪些字段，也就是是否包含 omega/phi/kappa 或 yaw/pitch/roll。
     - 赛尔另一篇关于五镜头倾斜相机的文章说，处理后外方位元素（EO）会写进 EXIF 和 POS 文本。EO 通常包括角元素，但这只是推测。
     - 如果用户手里有随片 POS 文件，它很可能是比 EXIF 更好的位置来源，甚至可能带姿态，见下文“需要用户确认的假设”。

   **2. EXIF 高程基准：方案本身不依赖基准，但“地面约 12–13 m”是否合理无法最终判定。**

   - Exif 标准（2.3x）把 GPSAltitude 定义为相对 GPSAltitudeRef 所指参考面（海平面）的高度，标准本身没有指定椭球或大地水准面模型。
   - 实际设备常写成 WGS84 椭球高，Virtual Surveyor、fast.io 等资料都这样说明无人机照片的 GPSAltitude。
   - 盐城一带地面海拔很低：国家林业和草原局《国际湿地城市｜江苏盐城》称“全市地势平坦，大部分地区海拔不足5米”，中国天气网江苏站《关于盐城》称“绝大部分地区海拔不足5米，废黄河两岸为地势最高处，海拔4-6米”。
   - 盐城附近的大地水准面差距（高程异常）**没有查到可靠数值**。CNGG2011 论文只给出全国范围 −67.901 m 到 27.996 m；EGM2008 在华东的精度约 12 cm。
   - 结论：
     - 如果 GPS 高度是椭球高，地面椭球高 ≈ 正常高（约 2–5 m）+ 当地高程异常。只要后者是正几米到十米左右（未核实），12–13 m 就说得通。
     - 如果 GPS 高度是海拔，12–13 m 比实际高约 8–10 m，处在 ±6–8 m 测量不确定度的边缘。
     - 这两种情况都不影响修复：地面高程和相机高度在同一基准里一起估计，离地高度只取两者之差。

   **3. OpenSfM：与 RC4 的描述一致，并补充一个发现。**

   - 以下内容按 mapillary/OpenSfM main 分支的 

     ```
     reconstruction.py
     ```

      核对：

     - `two_view_reconstruction_general` 先跑 5 点法和平面法，取内点多的那个。返回值是 `cv2.Rodrigues(R_curr.T)` 和 `-R_curr.T·t_curr`，含义与 `x_new = Rodrigues(R)·x_ref + t` 一致。
     - `_pair_reconstructability_arguments` 的阈值是 `4 * five_point_algo_threshold`，默认 0.004，即 0.016。
     - `pairwise_reconstructability` 要求 `outlier_ratio >= 0.3`，否则得分为 0。OpenSfM 文档《Incremental reconstruction algorithm》原文为：“We compute the number of outliers of the model and accept it only if the portion of outliers is larger than 30%.”
     - OpenDroneMap 社区用户 joelmeijering 在 2024-06-07 的帖子《Reconstruction failed when explicitly setting correct focal ratio》（基于 ODM 3.5.0 所用的 OpenSfM 分支）报告过同一现象：在 camera_models.json 里填入约 2.2 的正确焦距比后，只有 planar 模式能重建；所有像对的外点比例都低于 0.3，全部被拒绝。

   - **未核实**：“公共 track ≥ 50”这一条没在我读到的代码段里找到。Prompt 里没有引用这个数字作为依据。

   - **补充发现**：main 分支的 `two_view_reconstruction_plane_based` 用 `np.argmax(map(len, motion_inliers))` 选单应分解的解。在 Python 3 下对 map 对象取 argmax 恒为 0，也就是总取第一个解。这进一步说明平地上需要单独评估单应候选。已写入 Prompt 的 RC4，并要求以本机 OpenSfM 源码为准核对。

   - **未完全核实**：`align_orientation_prior` 的取值为 horizontal / vertical / no_roll，默认 horizontal。`align.py` 里 vertical 的含义是“假设相机朝下看地面”。`align_method: orientation_prior` 这个具体取值我没在源码里直接看到。

   **4. OpenCV：一致。**

   - `decomposeHomographyMat` 最多返回 4 组（R, t, n），即 2 个不同解加上各自的“相反解”；`rotations[k]`/`translations[k]` 是从源相机到目标相机的坐标变换，与 `x_new = R_rel·x_ref + t` 一致。
   - `estimateAffinePartial2D` 估计的是 4 自由度变换（平移 + 旋转 + 均匀缩放），即相似变换。
   - `findHomography` 的 RANSAC 阈值单位与输入点相同。代码里输入的是归一化坐标 x/z，所以 0.004 约等于 0.004 rad，在 f = 2653 px 时约 10.6 px。

   **5. 摄影测量依据：有可引用的出处。**

   - Ma、Soatto、Košecká、Sastry 的教材（Chapter 5, *Reconstruction from two calibrated views*）给出：本质矩阵对应 4 组位姿解，并单独讨论了平面场景的单应矩阵。
   - Horn 的 *Recovering Baseline and Orientation from 'Essential' Matrix* 说明：一个本质矩阵恰好对应两组基线/姿态组合。
   - 一项位姿估计专利的综述中写道：内参已知、平面未知时，两视图存在两个本质矩阵解，除非基线垂直于平面。
   - Tsai 与 Longuet-Higgins 给出了平面两视图两种解释的闭式解。
   - 基高比与高程精度的关系（σZ ≈ (H/B)·(H/f)·σpx）是摄影测量的标准结论，但我没有查到可直接引用的具体教材页码，报告里不引用具体出处。

   **6. Cesium：一致。**

   - `SingleTileImageryProvider` 假定图像是地理投影（WGS84/EPSG:4326），用 GeographicTilingScheme 渲染，按经纬度矩形铺在球面或地形表面上。所以接入地形不会改变贴图之间的水平缺口。
   - World Terrain 来自 Cesium ion，需要 ion token。
   - 我核实的是当前文档，没有逐字核对 1.117 版。
   - **风险提示**：如果当前 viewer.html 用的是带高度的 Entity rectangle，而不是影像图层，那么启用地形后贴图可能被地形遮住。这是“不接入地形”的又一个理由。

   **7. 相机标定入口：一致。**

   - OpenSfM 在项目目录读取 `camera_models_overrides.json`，结构与 `camera_models.json` 相同，优先级高于内置数据库和 EXIF。
   - ODM 每次处理都会生成 `cameras.json`，可以通过 `--cameras` 传给其他数据集复用，常配合 `--use-fixed-camera-params`。
   - 赛尔宣称相机“出厂经过双重（室内/室外）精密测绘标定”，但**没查到** 61 MP 全画幅 + 40 mm 镜头的具体畸变量级。

   **8. Codex 提示词写法：Prompt 已按以下建议组织。**

   - OpenAI Codex 的《Best practices》页面建议：
     - 长期规则放进 AGENTS.md，任务 Prompt 只写本次任务。原文为：“Think of AGENTS.md as an open-format README for agents. It loads into context automatically”。
     - 写清构建和测试命令，让代理能自己验证；
     - 多步骤任务先做计划；
     - 每个任务都给出目标、上下文、约束和完成标准。指南入门清单原文为：“Give Codex the right goal, context, constraints, and done-when”。
   - 对应到 Prompt：第 0 步要求先读代码、跑基线测试、列计划；每一步都给了自检命令，并要求小步提交；验收标准写成可执行命令。
   - 这次没有要求 Codex 修改 AGENTS.md，可作为后续改进。

   ## 待确认 / 风险（不改参考代码，只列出来）

   - **测试 import 路径**：`test_pair_geometry.py` 用的是 `from realtime.tests.synthetic import Flight`，第七节却写“放到本机现有测试目录”。如果本机测试不在 `realtime/tests/`，Codex 需要调整 import，但不能改测试逻辑。Prompt 第 8 步已写明。
   - **坐标一致性**：`_georeference_pair` 里的 `p1/p2` 必须是传给 `two_view_reconstruction_general` 的同一组 OpenSfM 归一化坐标，否则 `pixel_bearing_many` 算出的方位向量是错的。Prompt 第 5 步已要求核对。
   - **homography 分支**：走 homography 时 `rel.R` 会被换成 3×3 矩阵，`rel.method` 换成 `"homography"`。`decide_ex` 的 relative_chain 和 rotation_only 不会对它调用 `_rel_rotation`，但如果本机还有其他地方用到 `rel.R`，就要确认能处理矩阵形式。
   - **FootprintError**：`reproject_stale` 里捕获的 `FootprintError` 要从本机 `footprint.py` 导入，名字以本机为准。
   - **焦距**：照片 EXIF 按 36 mm 等效计算出 2653.3 px，手册传感器宽 35.7 mm 对应约 2675.6 px。按上面的分析，这一差异对贴图尺寸基本没有影响。
   - **积压时**：航带首帧可能保持猜测的航向（已列为已知限制）。

   ## 需要用户确认的假设

   1. 相机是装在三轴云台上（X-Port 标配），还是拆掉云台用 J30J 硬连接在固定翼或垂起机上？
   2. 有没有随片 POS 文件（相机 TF 卡里的 “GPS” 盘，或赛尔航测管家导出的 POS 文本）？如果有，里面是否带姿态角？那会是比 EXIF 更好的位置和姿态来源。
   3. GPS 是单点、RTK 还是 PPK？相机屏幕显示的状态码是 16、34 还是 50？这决定 `gps_rel_accuracy_m` 用 0.5 m 是否偏保守。
   4. 拍摄间隔是多少？X-Port 手册给的最小间隔是 1.2 s，Aeromotus 写的是 ≥ 0.8 s。
   5. 监视目录里是否全部是 4 倍降采样的 2388 × 1592 影像？
   6. 计划航高大约多少（米，相对地面）？如果知道，可以用 `--assumed-agl` 让首批照片先贴出来，之后会被自动替换。