// Cesium 无人机影像叠加查看器配置文件
// 修改此文件以声明要加载的 KML 文件列表
window.OVERLAY_CONFIG = {
    // KML 与 JPG 文件所在目录（相对 HTTP 服务根目录，以 / 结尾）
    basePath: '/data/longpath/',
    // 要加载的 KML 文件列表（与 JPG 同名同目录）
    kmlFiles: [
        'DJI_20230720175812_0001_V.kml',
        'DJI_20230720175814_0002_V.kml'
    ],
    staticMaxSide: 4096,
    live: {
        enabled: false,
        apiUrl: '/api/overlays',
        pollMs: 1000,
        maxLayers: 60,
        follow: false
    }
};
