# 本机环境报告

检查日期：2026-11-13（Asia/Shanghai）。

## 原始项目

工作目录 `D:\opendronemap`。原始目录含 `cesium/output` 与 `incoming`，
`output` 内 `img2kml.py`、`viewer.html`、`config.js`、`README.md` 全部存在。
开始时不是 Git 仓库；已建立仓库并提交原始快照 `11dbfb8`。

## ODM 获取

- 未提供 `--odm-root`，`ODM_ROOT` 未设置。
- `C:\ODM`、`D:\opendronemap\odm_win`、`D:\opendronemap\ODM` 开始时均不存在；无 VERSION、环境或 OpenSfM 可核验。
- Docker 客户端 28.3.2 已安装，但 `desktop-linux` daemon 未启动。
- [官方最新发布](https://github.com/OpenDroneMap/ODM/releases/tag/v3.6.2) 为 3.6.2；官方资产页面显示 Windows 安装包 234 MB。
- 下载源：`https://github.com/OpenDroneMap/ODM/releases/download/v3.6.2/ODM_Setup_3.6.2.exe`。
- 官方 SHA256：`c9dbfabf0d066529a7b6c753fd45bf3366a0314266160cd677373bab4caff294`。
- GitHub API 请求遇 TLS EOF，改用官方发布网页获取资产信息。Windows 吊销服务器不可达，curl 使用 `--ssl-revoke-best-effort`，保留证书链验证。

## 本机可用测试 Python

默认 Python 为 `C:\Users\User\AppData\Local\Programs\Python\Python38\python.exe`，无 numpy。
现有 `C:\Users\User\.conda\envs\gis_env\python.exe` 含 numpy 2.3.2、OpenCV 4.10.0，可用于无 OpenSfM 的单元测试。
未向任何现有 Python 环境安装包。

## 样例影像

目录 `D:\yancheng_compressed\wz_flight2`，674 个文件，首张 `X_006_00004.JPG`。
用户已明确不限制 006 或 `_V` 后缀，接收 JPG/JPEG。
Pillow 从首张读取：2388×1592，Make `ShareUAV`，Model `S6100_X_40`，Orientation=1，
GPS 纬度 33.3222649，经度 120.2977469，高度 142.737 m。
样例未含大疆 XMP、Gimbal*Degree 或 RelativeAltitude。
用户确认继续使用垂直向下姿态、GPS 航迹航向；没有相对高度时按文档回退地面高程 `GPSAltitude − 30`，首张为 112.737 m，并记录告警。

## 安装及自检结果

安装成功：`D:\opendronemap\odm_win`，VERSION `3.6.2`。
安装包大小 244864104 字节，SHA256 与官方一致。静默安装日志在 `.downloads/install.log`。
运行时为 `venv/Scripts/python.exe`（Python 3.12），不是 pixi。`run.bat`、`win32env.bat` 存在。
`win32env.bat` 设置 VIRTUAL_ENV、PATH、GDAL/PROJ 路径；我们的启动器调用它后运行项目模块。
`SuperBuild/install/bin/opensfm/opensfm`、`opendm/context.py` 全部存在。
实际 numpy 2.3.2、OpenCV 4.12.0；没有执行 pip install，也没有修改 ODM 源码。
完整运行时核验：Python 3.12.9、SciPy 1.16.1、Pillow 11.3.0、pyproj 3.7.1、
ExifRead 3.5.1、PyYAML 6.0.2、networkx 3.6.1。lxml 不在该安装包中，实时流程使用标准库 XML。
GPU 为 NVIDIA GeForce RTX 4070 Laptop GPU，驱动 617.42；OpenSfM `pypopsift` 与
`pyfeatures.dspsift` 绑定可导入。OpenCV 未构建 `xfeatures2d`，SURF 不可用。

验证命令（在 `cesium`）：`run_live.bat --selftest`，退出码 0，输出 `SELFTEST OK`。
已成功导入 `pymap`、`pygeometry`、`pysfm` 和所有要求的 Python 模块。
详细签名、源码 SHA1 和兼容差异见 `API_NOTES.md`。

原生 `opensfm.exif.extract_exif_from_file` 对首张 ShareUAV 抛出 `IndexError`：
GPSAltitudeRef 是 ASCII NUL，exifread 解码为 `values=''`，OpenSfM 直接取 `[0]`。
项目适配层只对这一已验证的空值做正规化（原标签为 NUL/0），不改变 ODM。
正规化后 OpenSfM 实测数据：

```json
{
  "make": "ShareUAV", "model": "1", "width": 2388, "height": 1592,
  "projection_type": "brown", "focal_ratio": 1.1111111111111112,
  "orientation": 1, "capture_time": 1744365998.0,
  "gps": {"latitude": 33.3222649, "longitude": 120.29774689999999, "altitude": 142.737},
  "camera": "v2 shareuav 1 2388 1592 brown 1.1111"
}
```

OpenSfM 对 ShareUAV 的机型处理得到 model `1`，这与 Pillow 的原始型号不同。
674 张全部为同一原始型号，无 Gimbal 字段，GPS 高度范围 136.647–146.663 m。
样例缺少真实地面高度与云台方向，30 m 航高与垂直向下是假设；它们会影响覆盖范围、参考帧选取及匹配结果，不能把本次显示结果当作测绘精度验收。
