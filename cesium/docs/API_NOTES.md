# 本机 OpenSfM API 核对

## 本次尺度修复补充核对（2026-11-13）

- 本机 `reconstruction.py:311` 使用 `np.argmax(list(map(len, motion_inliers)))`，
  已把迭代器转成列表。修复文档中提到的 `argmax(map(...))` 问题不适用于本机，未修改 ODM。
- `two_view_reconstruction_general` 内部直接对传入的 `p1/p2` 调用
  `camera.pixel_bearing_many`。项目保留同一组归一化图像坐标及内点整数索引，
  不再把这些坐标额外除以焦距后传给相机。
- 两视图旋转返回旋转向量，约定为 `x_new = R_rel @ x_ref + t_rel`；
  本机五点法返回 `Rodrigues(R_curr.T)` 和 `-R_curr.T.dot(t_curr)`，
  平面法返回其已转换的相机位姿。单应候选在项目内处理，允许 `rel.R` 为 3×3 矩阵。
- 本机窗口起始像对确实要求旋转模型外点比例至少 0.3，使用
  `4 * five_point_algo_threshold`。项目默认在至少三张、有 OPK 姿态时才尝试窗口重建。
- EXIF ASCII NUL 兼容、四返回值 tracking、六参数 tracks manager 均保留。
  本次没有修改 ODM 安装文件，也没有安装依赖。

2026-11-13；ODM 3.6.2，官方 Windows 安装包。
源码路径 `D:\opendronemap\odm_win\SuperBuild\install\bin\opensfm\opensfm`。
安装包没有可用 Git 提交目录，用以下 SHA1 标识实际 Python 文件。

| 文件 | SHA1 |
|---|---|
| features_processing.py | dc02099e439aa0ac8456565764cf3699e2892fd8 |
| matching.py | 3a41ec2a6782f1d972f397fcc42a19173d78d695 |
| reconstruction.py | b5cf8f7ae490912c6166ee69da6d08aa3d5d45a3 |
| tracking.py | 8ba9790a6a579093ebce20dcb07301639a90e7e4 |
| exif.py | 3d90901b8ae76188940f30ca8bb4ad0ad9d91f7e |
| geo.py | 4e632536825c9dd58270a8c945e5db328e34332f |
| geometry.py | a40225054b7076de2985dcc307b24e61dbfe9825 |
| dataset.py | b64fadf86bc93fc8584abd43df1ee958a21ab25a |
| config.py | afd25550099009e021f4977f92e707a450f31041 |
| align.py | f0f0f6ec9ddf46a03f8c5ccc8a568560494dffcf |

## 与方案提交 1187711 的差异

1. 本机是 `venv` 布局，`win32env.bat` 配置环境。启动器不写死 pixi 路径，不调用 ODM 批处理流程。
2. `exif.extract_exif_from_file(fileobj, image_size_loader, use_exif_size, name=None)` **没有** `default_projection_type` 位置参数。本机 `actions/extract_metadata.py` 在提取之后处理默认投影与 `camera_projection_type`，再更新 `camera_id`。
3. `tracking.load_features(data, images)` 返回 **4** 个字典：features、colors、segmentations、instances；没有 depths。
4. `tracking.create_tracks_manager(features, colors, segmentations, instances, matches, min_length)` 只有这 **6** 个参数。
5. `tracking.load_matches(data, images)` 返回 dict；`dict(result)` 对本版本可用。
6. 本机 OpenSfM shell 入口没有 `LD_PRELOAD` 或 tcmalloc。Linux 启动器按用户机器实际安装的入口是否提及 tcmalloc 决定预加载；不能强行把 master 的环境假设套在 3.6.2 上。Linux/Docker 路径未在本机实跑。
7. `opendm.context` 在本机只追加模块路径；Windows DLL 注册实际由 `opensfm/__init__.py` 完成。

## 已核对的核心调用

```text
run_features_processing(data, images, force)
match_images_with_pairs(data, config_override, exifs, pairs, poses=None)
save_matches(data, images_ref, matched_pairs)
clear_cache()
two_view_reconstruction_general(p1, p2, camera1, camera2, threshold, iterations,
                                check_reversal=False, reversal_ratio=1.0)
two_view_reconstruction_rotation_only(p1, p2, camera1, camera2, threshold)
incremental_reconstruction(data, tracks_manager)
rotation_from_opk(omega, phi, kappa)
camera_id(exif)
camera_from_exif_metadata(metadata, data, calibration_func=calibration_from_metadata)
```

`two_view_reconstruction_general` 返回 `(R, t, inliers, report)`，纯旋转返回 `(R, inliers)`。
`incremental_reconstruction` 返回 `(report, reconstructions)`，只从 tracks manager 的 `shot_ids` 选图。
它会调用 `data.init_reference(images)`；本机实现只在 reference 文件不存在时写一次。
它不会直接保存 `reconstruction.json`；`grow_reconstruction` 的可选中间结果由
`save_partial_reconstructions=False` 禁止。正常过程会输出日志，并可能读取 GCP。

`rotation_from_opk` 接受弧度并返回世界 ENU 到相机右、下、前的矩阵。
`TopocentricConverter` 提供 `to_topocentric(lat,lon,alt)` 和 `to_lla(x,y,z)`。
默认配置含 `align_method=auto`、`align_orientation_prior=horizontal`，项目明确覆盖为
`orientation_prior`、`vertical`；其余项目配置只写本机支持的键。
默认 `feature_process_size=2048`，项目按方案先用 1024 并测量。

## ShareUAV 样例兼容

首张原始 `GPSAltitudeRef` 为 ASCII NUL；exifread 得到空 `values`。
OpenSfM `extract_altitude` 直接取 `values[0]`，触发 `IndexError`。
项目在外部适配层核验原始标签，再把空 `values` 正规化为 `[0]`；ODM 文件保持原样。
样例真实 EXIF 输出见 `ENV_REPORT.md`；无 OPK 和 RelativeAltitude。

`run_live.bat --selftest` 已实际输出 `SELFTEST OK`，退出码 0；该命令打印完整
`inspect.signature` 与 SHA1，便于后续升级时重新核对。

## 阶段 0：光束平差方案的源码核实（2026-11-14）

官方 [ODM v3.6.2 的 OpenSfM 构建配置](https://github.com/OpenDroneMap/ODM/blob/v3.6.2/SuperBuild/cmake/External-OpenSfM.cmake)
明确钉住 `c5328439465e6ace011f39077d1077d7b1cdd65d`。任务文档中的
`118771173cdf2ece8869f8b4e363d56a3d0b0c5c` 是核实时 ODM master 的配置，不能代指 v3.6.2。
本机 `VERSION` 为 `3.6.2`，安装目录仍无可用 Git 提交元数据。

核实方法：只读获取官方固定提交的 raw 文件，与本机对应文件全文比较；双方仅将
CRLF 换成 LF，不删除其他空白、不改代码。以下六个文件全部逐字一致：
`reconstruction.py`、`config.py`、`src/sfm/src/ba_helpers.cc`、
`src/bundle/bundle_adjuster.h`、`src/bundle/python/pybind.cc`、`src/bundle/pybundle.pyi`。
原始字节 SHA1 因换行不同而不同；本机 `reconstruction.py` 的 SHA1 仍为上表记录值。
这确认了所查实现与该提交一致，未声称已核对整个安装包的每个文件。

下表路径均相对本机源码根
`D:\opendronemap\odm_win\SuperBuild\install\bin\opensfm\opensfm`，行号来自本机文件。

| 核实项 | 本机证据与结论 |
|---|---|
| `reconstruct_from_prior` | `reconstruction.py:2015–2042` 完整函数复制参考系、相机和 shots，调用 `triangulate_shot_features`、`paint_reconstruction` 后返回，没有调用 bundle；不再只是搜索片段核实。 |
| up-vector 作用范围 | `src/sfm/src/ba_helpers.cc:578` 起的全局 `Bundle`，在 604–620 处理 alignment；675–682 添加 `std_dev=1e-3` 的 up-vector。全文件仅此处调用 `AddAbsoluteUpVector`；115 起的 `BundleLocal`、403 起的 `BundleShotPoses` 不添加。`vertical` 对应 `(0,0,-1)`，属于很强的软约束，并非固定旋转。 |
| `auto` 回退 | 同文件 853–878：对齐约束点数 `<3`，或超过一个特征值 `<1e-10`，或最大/中间特征值比 `>5e3`，返回 `orientation_prior`。808–850 表明这些点来自启用的 GCP 三角化坐标及具有 GPS 的 shot 中心，不是所有连接点；是否回退取决于实际约束分布。 |
| 点位置/高程先验 | `src/bundle/bundle_adjuster.h:175–176` 声明 `AddPointPrior(id, position, Vec3d std_deviation, bool has_altitude_prior)`；`src/bundle/src/bundle_adjuster.cc:225–236` 保存先验位置、各轴 sigma 和高度标志。本机确有此能力，不能称其完全无法表达点的高程先验。 |
| Python 绑定 | `src/bundle/python/pybind.cc:65–89` 绑定 `add_rig_instance_position_prior`、`add_point_prior`、`add_point_projection_observation`、`add_absolute_up_vector/pan/tilt/roll`；`src/bundle/pybundle.pyi:24–42` 有对应签名。此次只核对源码和 stub，未导入或实际调用 pybundle 二进制。 |
| 默认配置与起始像对 | `config.py:286,288` 为 `align_method="auto"`、`align_orientation_prior="horizontal"`；`reconstruction.py:177–184` 要求旋转模型外点比例 `>=0.3`。 |

可追溯的官方固定提交源码：
[reconstruction.py](https://github.com/OpenDroneMap/OpenSfM/blob/c5328439465e6ace011f39077d1077d7b1cdd65d/opensfm/reconstruction.py)、
[ba_helpers.cc](https://github.com/OpenDroneMap/OpenSfM/blob/c5328439465e6ace011f39077d1077d7b1cdd65d/opensfm/src/sfm/src/ba_helpers.cc)、
[bundle_adjuster.h](https://github.com/OpenDroneMap/OpenSfM/blob/c5328439465e6ace011f39077d1077d7b1cdd65d/opensfm/src/bundle/bundle_adjuster.h)、
[Python 绑定](https://github.com/OpenDroneMap/OpenSfM/blob/c5328439465e6ace011f39077d1077d7b1cdd65d/opensfm/src/bundle/python/pybind.cc)、
[pybundle.pyi](https://github.com/OpenDroneMap/OpenSfM/blob/c5328439465e6ace011f39077d1077d7b1cdd65d/opensfm/src/bundle/pybundle.pyi)、
[config.py](https://github.com/OpenDroneMap/OpenSfM/blob/c5328439465e6ace011f39077d1077d7b1cdd65d/opensfm/config.py)。

以上为阶段 0 核实记录，没有修改 ODM 源码、安装包或项目的 OpenSfM 配置。
