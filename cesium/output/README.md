# 无人机影像 Cesium 三维球叠加工具包

将带有 **经纬度、高度、姿态角** 元数据的航拍影像叠加到 Cesium 三维地球上的完整解决方案。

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

实时程序直接调用 ODM 附带的 OpenSfM，不运行整套 ODM 工作流。默认监视
`D:\opendronemap\incoming` 的顶层目录，接受 `.JPG` 和 `.JPEG`，大小写不限，
不限制文件名前缀或 DJI 后缀。启动时已有的影像也会读取。影像必须带可用的 GPS
经纬度和高度；没有云台姿态时，按垂直向下和 GPS 航迹方向处理，并在 manifest 中注明假设。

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

默认先发布先验位姿贴图（`rev=0`），定向后发布新版本并替换对应图层。
根据本机真实回放，默认特征改为 `AKAZE`、处理尺寸 `1600`。
可用 `--feature-type HAHOG --feature-process-size 1024` 切回方案初始配置。
恢复会话会沿用原来的特征配置；显式指定不一致的特征参数会报错，避免混用缓存。
目录检测、排队、SfM 和浏览器轮询都会影响延迟；“约 2 秒”是验收目标，
实测结果以 `docs/BENCHMARK.md` 为准。`config.js` 的 `live` 可修改轮询周期、
图层上限和是否跟随镜头，默认每秒轮询、最多保留 60 个航拍图层。
刷新页面会重新获取当前会话；服务器换会话后，页面自动清空旧图层。
不带 `?live=1` 且 `live.enabled=false` 时仍按原配置读取静态 KML。

地面高程按 `--ground-alt <米>`、首张影像绝对高度减相对高度、
GPS 高度减 30 米的顺序确定。最后一种属于假设，会在记录中提示。
`--backlog-policy latest` 是默认策略，积压超过 `--max-lag-s 5` 时保留先验图并跳过该张 SfM；
使用 `--backlog-policy all` 可要求所有影像都尝试定向，但延迟可能持续增长。

实时结果位于 `output/live/<session>/`：

- `overlays/*.png`：北朝上、保留透明区域的贴图，默认最长边 1536 像素。
- `kml/*.kml`：对应 PNG 的地理矩形 KML。
- `manifest.json`：每张影像的最新版本、原始与矫正位姿、相对定向诊断、各步耗时和处理状态。

工作副本和 OpenSfM 缓存在 `work/<session>/`，工作影像使用 ASCII 名称。
旧版 PNG 在新版本发布后保留 30 秒，供正在加载的浏览器完成请求，再清理。
停止后可用 `run_live.bat --watch D:\opendronemap\incoming --session flight01 --resume`
恢复同一会话。已完成且未被覆盖的影像会跳过；未完成影像继续处理；已有特征可复用。
同名源文件被覆盖时会生成 `__v2` 等新 ID，并记录 `replaces`，不会静默覆盖历史记录。

| 状态 | 含义 |
|---|---|
| `sfm_window` | 小窗口重建得到位姿，且通过位置、航向和倾斜门限 |
| `relative_chain` | 用两视图相对旋转和参考帧的位置改正量矫正 |
| `rotation_only` | 基线较短，使用纯旋转定向 |
| `prior_bias` | 使用近期成功定向的平滑偏差修正先验 |
| `prior` | 使用影像元数据先验，或没有足够匹配 |
| `prior_backlog` | 因积压跳过 SfM，保留先验贴图 |
| `skipped:*` | 缺少必需元数据、文件不完整或足迹无效，原因写在 `msg` |

API：`GET /api/overlays?since=0` 返回当前会话的所有最新记录；后续传入已收到的
`server_seq` 获取增量。`GET /api/status` 返回状态计数、队列及运行信息。

### 回放和验证

先启动实时服务，在另一个终端回放。这里沿用用户指定样例目录；程序不限定 `X_006` 前缀。

```bat
cd /d D:\opendronemap\cesium
python tools\replay.py --src D:\yancheng_compressed\wz_flight2 --dst D:\opendronemap\incoming --rate 1 --limit 100
```

回放工具只用标准库，可用系统 Python。`--slow-write` 模拟分块慢写，
`--shuffle` 模拟乱序；`--pattern` 可限制此次回放的文件。工具会覆盖目标目录的同名文件，
需要全新基准时请使用新监视目录和新 session。
在已激活的 ODM Python 环境中运行：

```bat
python -m unittest discover -s realtime/tests -v
python -m realtime.report --session flight01
```

### 已知限制

此流程采用局部平地假设，不生成稠密点云、三维网格或测绘级正射成果。
足迹计算暂不补偿镜头畸变；约 2 km 内使用 ENU 平面和经纬度栅格近似。
元数据高度可能来自不同基准；无云台姿态、低纹理、低重叠和短基线会降低定向质量，
回退状态须结合 `manifest.json` 判断。小窗口独立平差也可能使相邻贴图略有错位。
固定图层上限只限制浏览器内存，源文件和特征缓存仍需按会话管理磁盘空间。

Cesium 默认从 CDN 加载、OSM 默认在线访问；离线使用时，将 Cesium 1.117 的
`Build/Cesium` 完整目录（含 `Assets`、`Widgets`、`Workers`、`ThirdParty`）放到
HTTP 根目录下，并修改 `viewer.html` 的脚本/CSS 地址；底图也需改用可访问的服务。
原静态 KML 示例引用的 `/data/longpath/` 需由用户提供实际影像与 KML。
ODM 使用 AGPL-3.0，本方案按内部使用实现；以后对外提供服务或分发前需评估相应许可义务。
