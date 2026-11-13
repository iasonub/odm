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
