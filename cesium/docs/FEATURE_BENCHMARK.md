# 特征提取基准

这是特征提取耗时，不是端到端实时贴图延迟。运行于 2026-11-13，ODM 3.6.2 的
Python 3.12.9 / OpenCV 4.12.0；GPU 为 RTX 4070 Laptop GPU（驱动 617.42）。
主流程的匹配、相对定向、小窗口重建、单应出图、HTTP 和浏览器延迟见 `BENCHMARK.md`。

每组用样例目录前 5 张 JPG，2388×1592，独立工作目录和新特征缓存；
同一进程顺序测量 6 种类型 × 3 种尺寸，共 90 次提取。
`processes=1`，`feature_min_frames=4000`。计时包围
`run_features_processing(data, [name], False)`，包含读图、提特征与写特征文件，
不含复制源图和 EXIF 入库。基准期间没有并发运行主流程的 SfM。

```powershell
cd D:\opendronemap\cesium
..\odm_win\venv\Scripts\python.exe tools\benchmark_features.py --odm-root D:\opendronemap\odm_win --src D:\yancheng_compressed\wz_flight2 --count 5 --types HAHOG,SIFT,ORB,AKAZE,DSPSIFT,SIFT_GPU --output docs\feature_benchmark.json
```

| 类型 | 尺寸 | 中位数 (s) | P95 (s) | 每张特征数范围 |
|---|---:|---:|---:|---:|
| HAHOG | 1024 | 0.525 | 0.542 | 5080–5213 |
| HAHOG | 1600 | 0.621 | 0.633 | 5498–5770 |
| HAHOG | 2048 | 0.810 | 0.835 | 5811–5925 |
| SIFT | 1024 | 1.331 | 2.815 | 4688–5763 |
| SIFT | 1600 | 4.934 | 4.954 | 6000–6001 |
| SIFT | 2048 | 7.624 | 7.686 | 4119–6000 |
| ORB | 1024 | 0.059 | 0.263 | 3199–3435 |
| ORB | 1600 | 0.084 | 0.095 | 3906–3993 |
| ORB | 2048 | 0.095 | 0.101 | 4000 |
| AKAZE | 1024 | 0.134 | 0.137 | 114–187 |
| AKAZE | 1600 | 0.279 | 0.979 | 1004–1668 |
| AKAZE | 2048 | 1.682 | 1.866 | 3137–4000 |
| DSPSIFT | 1024 | 4.750 | 5.349 | 1582–1824 |
| DSPSIFT | 1600 | 10.451 | 10.595 | 4000 |
| DSPSIFT | 2048 | 5.793 | 10.486 | 4000 |
| SIFT_GPU | 1024 | 1.531 | 1.712 | 4031–6438 |
| SIFT_GPU | 1600 | 0.423 | 0.962 | 5661–8055 |
| SIFT_GPU | 2048 | 0.591 | 0.688 | 11596–16689 |

原始每张耗时、特征数与错误字段在 `feature_benchmark.json`，18 组均未抛异常。
日志保存在 `.test-artifacts/feature_benchmark.log`（不入库）。SURF 需要本机没有的
OpenCV `xfeatures2d`，因此未纳入成功配置。

AKAZE 1024 很快，但本组只有 114–187 个特征，不能仅凭速度替换默认配置。
ORB 需要适配二进制描述子的匹配器，并验证实际内点数与位姿门限。
HAHOG 1024 在本次独立测试中达到约 0.53 s，产出约 5100 个特征，是保留的比较基线。
GPU 首组包含 CUDA 初次初始化；后续组较快，但特征更多也会增加匹配开销。
GPU 日志中的中间 `no descriptors extracted` 警告没有导致最终空文件：最终特征数如表。

样本仅 5 张且测试顺序固定，P95 是这 5 次的插值分位数，不能视为长时间稳定性保证。
默认配置应结合真实回放的匹配、定向成功率和先验发布延迟确定。
