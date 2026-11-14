# 无人机影像 Cesium 三维球叠加工具包

将航拍影像叠加到 Cesium 三维地球。静态模式读取 KML；实时模式使用 GPS、相对定向和地面模型，缺少姿态角时可从重叠像对估计。

## 目录结构

```
output/
├── README.md        # 本说明文档
├── img2kml.py       # KML 生成脚本（Python，从 EXIF 计算地面投影坐标）
├── viewer.html      # Cesium 三维地球查看器（通用）
└── config.js        # 查看器配置文件（声明要加载的 KML 文件）
```

## 快速开始

### 1. 生成 KML

```bash
# 批量处理某目录下所有 JPG
python img2kml.py /path/to/photos/

# 处理单个文件
python img2kml.py /path/to/photo.JPG
```

依赖：`pyexif`、`Pillow`、`pyproj`、`astropy`

### 2. 配置查看器

编辑 `config.js`，列出 KML 文件路径：

```js
window.OVERLAY_CONFIG = {
    basePath: '/path/to/photos/',   // JPG 与 KML 所在目录（相对 web 根目录）
    kmlFiles: [
        'DJI_20230720175812_0001_V.kml',
        'DJI_20230720175814_0002_V.kml'
    ]
};
```

### 3. 启动 HTTP 服务器并访问

```bash
# 必须通过 HTTP 访问（Cesium 的 Web Workers 不支持 file:// 协议）
python -m http.server 8080
```

浏览器打开 `http://localhost:8080/output/viewer.html`

---

## 原理说明：从影像元数据到三维球叠加

### 所需输入元数据

| 参数 | 说明 | 来源示例 |
|------|------|----------|
| GPS 经度/纬度 | 相机中心点地理坐标 | `GPSLongitude` / `GPSLatitude` |
| 相对高度 | 拍摄点距地面高度 | `GPSAltitude` 减去地面高程 |
| 偏航角 yaw | 云台水平指向角（北为 0°） | `GimbalYawDegree` |
| 俯仰角 pitch | 云台俯仰角（水平为 0°，垂直向下为 -90°） | `GimbalPitchDegree` |
| 横滚角 roll | 云台横滚角 | `GimbalRollDegree` |
| 图像尺寸 | 像素宽高 | `ExifImageWidth` / `ExifImageHeight` |
| 视场角 FOV | 相机镜头视场角 | 镜头参数 |

以上元数据可来自 EXIF（如大疆无人机 JPG）、飞控日志或遥测数据，不限于 EXIF。

### 第 1 步：图像像素 → 地面坐标投影（`im_to_ground`）

核心数学：以图像中心为原点（x 向右、y 向上），对任意像素 $(x_p, y_p)$ 计算其对应的地面投影坐标。

1. 像素焦距（像素单位）：

   $$f = \frac{W/2}{\tan(FOV/2 \times \pi/180)}$$

2. 姿态角转弧度：

   $$\alpha = -pitch \times \pi/180,\quad \beta = -yaw \times \pi/180,\quad \gamma = roll \times \pi/180$$

3. 透视投影方程（分母）：

   $$D = f\cos\gamma\sin\alpha - y_{im}\cos\alpha + x_{im}\sin\alpha\sin\gamma$$

4. 地面坐标 $X_g, Y_g$：见 `img2kml.py` 中 `im_to_ground()` 函数的完整实现。

5. 对四个角点 $\left(\pm W/2,\ \pm H/2\right)$ 分别计算，再经投影逆变换（如 CGCS2000 高斯-克吕格 → 大地坐标）得到四角经纬度。

### 第 2 步：生成 KML（含偏航角元数据）

KML 的 `gx:LatLonQuad` 记录四角经纬度，`<ExtendedData>` 记录精确偏航角供前端修正方向：

```xml
<GroundOverlay>
  <Icon><href>photo.JPG</href></Icon>
  <gx:LatLonQuad>
    <coordinates>左下lon,lat,0 右下lon,lat,0 右上lon,lat,0 左上lon,lat,0</coordinates>
  </gx:LatLonQuad>
</GroundOverlay>
<ExtendedData>
  <Data name="rotation_deg"><value>179.4</value></Data>
  <Data name="image_size"><value>5280x3956</value></Data>
</ExtendedData>
```

### 第 3 步：Cesium 前端渲染（Canvas 旋转 + 单瓦片叠加）

1. **解析 KML**：读取四角坐标，取经纬度极值构成地理矩形（西、南、东、北）。
2. **旋转修正**：读取 `rotation_deg`，在 Canvas 上对原图执行中心旋转。旋转角非 90° 倍数时输出 PNG 保留透明边角，叠加后自然透出底图。
3. **图层叠加**：将旋转后的图像作为 `SingleTileImageryProvider` 按地理矩形贴合至三维球表面。

```js
viewer.imageryLayers.addImageryProvider(
    new Cesium.SingleTileImageryProvider({
        url: rotatedImagePNG,
        rectangle: Cesium.Rectangle.fromDegrees(west, south, east, north)
    })
);
```

### 端到端数据流

```
影像(经纬度+高度+姿态角)
   → [img2kml.py] → KML(四角坐标 + 偏航角)
   → [viewer.html] → Canvas旋转修正 → PNG
   → [Cesium] → 三维球叠加展示
```

---

## 常见问题

- **Cesium 提示 token 401**：查看器已默认使用 OpenStreetMap 底图，无需 Cesium Ion token；如更换底图服务请自行配置密钥。
- **图片方向错误**：检查 KML 中 `rotation_deg` 是否为精确偏航角（勿四舍五入）。
- **必须用 HTTP 访问**：直接双击打开 HTML 会因 Worker 限制无法加载地球。
- **坐标偏差**：确认高度为相对地面高度（绝对海拔减地面高程），投影坐标系与影像所在区域匹配。

## 实时模式：逐张定向与贴图

本轮增加地面平面约束的滑动窗口光束平差和追加式状态日志。阶段 0 已用上一轮
674 张会话的匹配点通过离线闸门；这不等于新实时流程已完成实拍验收。
历史失败和后续回放结果均见 [实测报告](../docs/BENCHMARK.md)。

实时程序直接调用 ODM 附带的 OpenSfM，不运行整套 ODM 工作流。默认监视
`D:\opendronemap\incoming` 的顶层目录，接受 `.JPG` 和 `.JPEG`，大小写不限，
不限制文件名前缀或 DJI 后缀。启动时已有的影像也会读取。影像必须带可用的 GPS
经纬度和高度。没有姿态角时，垂直向下和 GPS 航迹方向只作为初始猜测；后续用
重叠照片的连接点、GPS 软约束和航带累计视差估计相机位姿及地面。
默认最新 8 张作为自由相机、至多 8 张已平差影像作为固定锚点；接受后可同时更新多张旧贴图。
发布的相机中心采用平差结果，可以偏离 GPS；有 OPK 的影像默认保留原路径。
相机可能朝前、朝后或朝侧安装，无姿态数据时不会用猜测的航向限制像对解。

在 Windows 终端运行：

```bat
cd /d D:\opendronemap\cesium
run_live.bat --selftest
run_live.bat --watch D:\opendronemap\incoming --session flight01
```

`run_live.bat` 探测已有 ODM 安装并激活它的环境，也可显式指定
`--odm-root D:\opendronemap\odm_win`。无需向 ODM 环境安装新 Python 包。
Linux/Docker 使用 `run_live.sh`，按本机 OpenSfM 启动脚本预加载 tcmalloc。
HTTP 服务仅监听本机 `127.0.0.1:8080`。打开：

[实时查看器](http://127.0.0.1:8080/output/viewer.html?live=1)

**没有可用高度来源时，先发布 `waiting_scale` 记录，不生成 PNG。**
第一对可用重叠影像确定尺度后，再贴出影像并补画参考帧。已有固定地面高程或
显式给出临时航高时，可以先显示先验贴图。定向和重投影会继续增加 `rev`，
浏览器按同一 ID 替换图层，版本不限于 0 和 1；无 PNG 的记录不会创建图层。
根据本机真实回放，默认特征改为 `AKAZE`、处理尺寸 `1600`。
可用 `--feature-type HAHOG --feature-process-size 1024` 切回方案初始配置。
恢复会话会沿用原来的特征配置；显式指定不一致的特征参数会报错，避免混用缓存。
目录检测、排队、SfM 和浏览器轮询都会影响延迟；“约 2 秒”是验收目标，
实测结果以 `docs/BENCHMARK.md` 为准。`config.js` 的 `live` 可修改轮询周期、
图层上限和是否跟随镜头，默认每秒轮询、最多保留 60 个航拍图层。
刷新页面会重新获取当前会话；服务器换会话后，页面自动清空旧图层。
不带 `?live=1` 且 `live.enabled=false` 时仍按原配置读取静态 KML。

地面高程来源按以下优先级使用。程序不再自动假设 30 米航高，也不直接把 GPS 高度当作离地高度。

| 来源 | 行为 |
|---|---|
| `--ground-alt <米>` → `argument_enu` | 固定地面高程，须与照片 GPS 高度使用同一基准；不会被自动估计覆盖 |
| 有效的绝对高度减相对高度 → `absolute_minus_relative` | 使用首个有效相对高度确定地面，之后固定；保留 DJI/OPK 数据路径 |
| 航带累计视差 → `ba_chain` | 平差接受后使用的地面高度；固定来源优先，后续单像对估计不能覆盖它 |
| 像对接缝闭合高度 → `sfm_seam` | 平差尚未接受时的回退估计；取最近 25 个有效像对估计的中位数，不作为可靠地面来源 |
| `--assumed-agl <米>` → `assumed_agl` | 可选的计划离地航高，只作临时值；首个有效像对估计出现后自动替换 |
| 没有以上来源 | 保持未知，等待尺度，不贴图 |

`--ground-alt` 与非零 `--assumed-agl` 不能同时使用；`--assumed-agl` 默认 0，表示不作假设，
不能为负数。两参数都不填即可自动估计。即使使用固定地面来源，后台仍记录像对估计数量
`ground_pairs` 和离散程度 `ground_spread_m`，便于发现给定高度与影像几何不一致。
`ba_chain` 累计至少 5 个航带像对后才计为可靠；固定来源始终可靠。
单像对样本数量再多也不会单独触发这个判定；可靠不代表已知测绘精度。

地面估计变化超过 `max(0.5 米, 航高的 1%)` 时，会重画最近 60 张中尚未稳定的贴图；
姿态修正或首次补图进入强制队列，不受这个年龄范围限制。每轮最多重画 3 张。
已用稳定地面绘制的贴图保留各自绘制高度，避免持续重复绘制；接缝指标按实际发布版本计算。
平差接受时，位移、旋转和地面变化引起的足迹位移估计超过 `ba_redraw_tol_m=0.5` 米，
就把对应旧贴图加入重画队列；新图总会绘制。整窗拒解时不发布该次平差的任何位姿。

`--backlog-policy latest` 是默认策略。延迟超过 `--max-lag-s 5` 秒时，每张只匹配前一帧，
同时入库阶段只发记录、暂不绘制 rev 0，每轮旧贴图重投影上限降为 1，优先保留几何计算。
这样减少低于 50% 航向重叠的航线因跳帧断链。超过其 3 倍且地面可靠时才完全跳过匹配，
采用已学习的姿态偏差或先验；尺度未稳定前每帧仍尝试定向。
使用 `--backlog-policy all` 可要求所有影像都尝试正常定向，但延迟可能持续增长。

实时结果位于 `output/live/<session>/`：

- `overlays/*.png`：北朝上、保留透明区域的贴图，默认最长边 1536 像素。
- `kml/*.kml`：对应 PNG 的地理矩形 KML。
- `manifest.json` 与 `manifest.journal.jsonl`：快照与追加日志，共同构成每张影像的最新版本、原始与矫正位姿、诊断、各步耗时和处理状态；
  另含 `ground_alt_enu`、`ground_src`、`ground_settled`、`agl_m`、像对估计和 `seam`。

每次发布追加一行并 flush/fsync，默认每 5 秒和正常关闭时压缩快照。
直接读取 `manifest.json` 可能漏掉尚未压缩的发布；报告、回放和验收工具均用
`realtime.state.load_manifest` 合并日志。恢复时忽略断电留下的未确认残行。

工作副本和 OpenSfM 缓存在 `work/<session>/`，工作影像使用 ASCII 名称。
`session.json` 保存 `ground_model` 的当前值、来源、航带像对数与样本；`pairs/*.npz` 保存用于接缝测量的
匹配方位向量，供恢复后重算。`seam.measurement=published_tiles` 表示指标使用两张已发布贴图
各自的位姿和绘制高度；参考帧重画后，其关联接缝也会更新。
`tracks/*.npz` 保存连接点特征下标和归一化坐标，恢复时按到达顺序重建各相机的平差引擎。
连接点仅对同一份特征文件有效；缓存缺失、损坏或特征文件已改变时，跳过该缓存并记录原因。
旧版 PNG 在新版本发布后保留 30 秒，供正在加载的浏览器完成请求，再清理。
停止后可用 `run_live.bat --watch D:\opendronemap\incoming --session flight01 --resume`
恢复同一会话。已完成且未被覆盖的影像会跳过；未完成影像继续处理；已有特征可复用。
同名源文件被覆盖时会生成 `__v2` 等新 ID，并记录 `replaces`，不会静默覆盖历史记录。
**旧会话的 `ground_src=gps_minus_30_assumed` 会拒绝恢复。必须换一个新的 `--session` 重新处理，**
不能用 `--resume` 沿用旧尺度。历史会话文件可保留作对照。

| 状态 | 含义 |
|---|---|
| `waiting_scale` | 地面高程未知，只发布记录，等待像对确定尺度 |
| `ba_window` | 地面平面约束的窗口光束平差已接受；可能由后续影像加入窗口后更新 |
| `pair_aligned` | 相对定向与 GPS 基线得到尺度和绝对姿态，并通过几何门限 |
| `pair_aligned_ref` | 参考帧由有效像对补定向并重贴 |
| `pair_similarity` | 三维像对解不可用，采用二维相似变换回退 |
| `pair_similarity_ref` | 参考帧由二维相似变换补定向 |
| `sfm_window` | 小窗口重建得到位姿，且通过位置、航向和倾斜门限 |
| `relative_chain` | 用两视图相对旋转和参考帧的位置改正量矫正 |
| `rotation_only` | 基线较短，使用纯旋转定向 |
| `prior_bias` | 使用近期成功定向学到的姿态偏差修正先验，可能出现在严重积压时 |
| `prior` | 使用影像元数据先验，或没有足够匹配 |
| `prior_backlog` | 尺度已稳定但严重积压，跳过匹配且没有可用姿态偏差，保留先验 |
| `skipped:*` | 缺少必需元数据、文件不完整或足迹无效，原因写在 `msg` |

API：`GET /api/overlays?since=0` 返回当前会话的所有最新记录；后续传入已收到的
`server_seq` 获取增量。`GET /api/status` 返回状态计数、队列及运行信息。
查看器显示状态颜色图例，以及最近发布记录的 ENU 地面高程、离地航高和接缝中位数/P90。
有平差诊断时还显示本帧求解是否接受、重投影 RMS、GPS 修正和求解耗时。

### 回放和验证

先启动实时服务，在另一个终端回放。这里沿用用户指定样例目录；程序不限定 `X_006` 前缀。

```bat
cd /d D:\opendronemap\cesium
python tools\replay.py --src D:\yancheng_compressed\wz_flight2 --dst D:\opendronemap\incoming --rate 1 --limit 100 --session flight01
```

此模式只用标准库，可用系统 Python；`--session` 指定已经运行的服务会话，等待本次影像处理完成后打印统计，
不会停止服务。不传 `--session` 时只复制文件，结束时不输出处理统计。

也可以在**已激活的 ODM Python 环境**中让回放工具启动新会话，完成后自动退出并打印统计：

```bat
python tools\replay.py --src D:\yancheng_compressed\wz_flight2 --dst D:\opendronemap\incoming_scale_check --rate 1 --limit 100 --run-live --session scale_check01 --port 8081
```

`--run-live` 必须指定新的 `--session`，使用当前 Python 启动实时程序。
可传 `--assumed-agl` 或 `--ground-alt`（回放工具要求二者互斥），以及 `--odm-root`；
这些参数只适用于 `--run-live`，不能修改已经运行的服务。`--port` 默认 8080，须与目标服务一致；
上例查看地址为 `http://127.0.0.1:8081/output/viewer.html?live=1`，仅在该回放服务运行期间可用。
`--wait-timeout` 默认 600 秒，用于等待启动和处理结束。验证自动定尺度时不要传任何高度参数。

`--slow-write` 模拟分块慢写，
`--shuffle` 模拟乱序；`--pattern` 可限制此次回放的文件。工具会覆盖目标目录的同名文件，
需要全新基准时请使用新监视目录和新 session。
在已激活的 ODM Python 环境中运行：

```bat
python -m unittest discover -s realtime/tests -v
python -m realtime.report --session flight01
python tools\validate_geometry.py --session flight01 --output docs\flight01_validation.json
```

查看器逻辑检查在可用 Node.js 的终端运行 `node tools\check_viewer.cjs`。

报告包含所有状态计数、`ba_window_fraction`、`prior_backlog_fraction`、地面估计、航高、每步耗时和延迟。
`ba.acceptance_rate` 的分母是有求解诊断的帧；`ba_window_fraction` 的分母是全部最终记录，
两者不同：首帧可以在后续窗口中得到平差位姿。`ba.rejection_reasons` 汇总拒解原因，
`ba.solve_ms` 与 `ba.gps_shift_m` 分别给出求解耗时和每次窗口内最大水平 GPS 修正的分布；
超过 200 ms、3 m 的次数也会报告。持续较大的 GPS 修正需要核查镜头标定。
`seam.median_m` 与 `seam.p90_m` 分别汇总每帧接缝中位数和 P90 的跨帧分布，
各含样本数、中位数、P90、P95 和最大值；它们不是合并全部同名点后的误差分布。
`ba_window_seam` 只统计平差状态，`pair_aligned_seam` 保留用于历史比较。验收要求
`ba_window` ≥80%、`prior_backlog` ≤2%、平差帧接缝中位数的跨帧中位数 ≤1.5 m/P90 ≤3 m、
最终 lag 中位数 ≤3 s；48/49 航高仍为 126±8 m，地面为 4–21 m。
首帧或参考帧可以由另一帧保存的有效接缝覆盖，无需虚构自己的接缝记录。真实数据是否达到要求，以
`docs/BENCHMARK.md` 的实测结果为准，不能只凭定向成功状态判断。

### 已知限制

此流程采用局部平地假设，不生成稠密点云、三维网格或测绘级正射成果。
足迹计算暂不补偿镜头畸变；约 2 km 内使用 ENU 平面和经纬度栅格近似。
元数据高度可能来自不同基准；低纹理、低重叠、短基线、GPS 噪声及快门时间不同步会降低定向质量，
回退状态须结合合并日志后的诊断和接缝判断。无姿态数据使用 numpy 窗口平差，
仍不调用 OpenSfM 的无姿态窗口重建分支；平差默认固定 `ba_k1=0.0`，不在线标定畸变。
`tools/ba_offline.py --calibrate` 仅用于离线评估，输出标定结果不会自动改写默认值。
本轮水平面模型不覆盖坡度 >1% 或大面积高差；此时可能被重投影/GPS 门限拒绝并回退。
严重积压时，航带首帧可能保留猜测航向；建筑和树木也不满足单一水平地面模型。
本次不接入 DEM 或 Cesium World Terrain；改变显示表面不能修正已有贴图四角的水平位置。
固定图层上限只限制浏览器内存，源文件和特征缓存仍需按会话管理磁盘空间。

Cesium 默认从 CDN 加载、OSM 默认在线访问；离线使用时，将 Cesium 1.117 的
`Build/Cesium` 完整目录（含 `Assets`、`Widgets`、`Workers`、`ThirdParty`）放到
HTTP 根目录下，并修改 `viewer.html` 的脚本/CSS 地址；底图也需改用可访问的服务。
原静态 KML 示例引用的 `/data/longpath/` 需由用户提供实际影像与 KML。
ODM 使用 AGPL-3.0，本方案按内部使用实现；以后对外提供服务或分发前需评估相应许可义务。
