# 实测验收记录

> 下方原 100 张记录保留作性能历史，不代表尺度/接缝精度通过。
> 该旧会话采用 `gps_minus_30_assumed`，新版拒绝恢复。
> 本次自动定尺度修复的新会话与几何验收见文末“尺度修复复测”。

测试日期：2026-11-13（Asia/Shanghai）。环境为 Windows、ODM 3.6.2，详见 [ENV_REPORT.md](ENV_REPORT.md)。
样例来自 `D:\yancheng_compressed\wz_flight2`，ShareUAV S6100_X_40，2388×1592。
所有耗时均为实际运行结果，未用模拟匹配或生成的影像替代 SfM。

## 最终配置与 100 张真实回放

默认使用 **AKAZE / 1600**，最长贴图边 1536，`backlog_policy=latest`。
用户确认在初始配置超过 3 秒后继续测试并调整默认配置。
会话 `live_demo_20261113`，用 `tools/replay.py --rate 1 --limit 100` 将前 100 张拷入默认 `incoming`。
100 张全部完成；每张均包含 rev=1、原始/最终位姿、相对定向诊断、步骤耗时、PNG 和 KML。
没有漏图、`skipped:*`、SfM 异常或 `prior_backlog`。

| 项目 | 中位数 | 95 分位 | 最大值 |
|---|---:|---:|---:|
| 发现文件到先验图发布 | 0.795 s | 1.063 s | 1.188 s |
| 发现文件到最终版本发布 | 1.423 s | 1.807 s | 1.931 s |
| 特征提取 | 0.355 s | 0.450 s | 0.548 s |
| 匹配 | 0.058 s | 0.105 s | 0.125 s |
| 两视图定向 | 0.027 s | 0.091 s | 0.101 s |
| 窗口重建尝试（84 次） | 0.041 s | 0.061 s | 0.121 s |
| 最后一次贴图生成 | 0.100 s | 0.128 s | 0.144 s |
| 定向任务总时间（含矫正后出图） | 0.601 s | 0.735 s | 0.847 s |

100/100 张在 2 秒内发布先验图。这里的起点是监视器首次发现文件，终点是服务器发布，
不包含首次发现之前最多约 0.5 秒的扫描间隔，也不是浏览器逐帧实测的显示延迟。
浏览器还存在最多约 1 秒的轮询等待、网络下载和绘制时间，因此不能据此保证每张在文件写入后 2 秒内可见。
浏览器实测限层、替换和刷新结果见 [BROWSER_CHECK.md](BROWSER_CHECK.md)。

| 最终状态 | 数量 |
|---|---:|
| sfm_window | 1 |
| relative_chain | 69 |
| prior_bias | 28 |
| prior | 2 |

70 张接受本张几何解，28 张采用近期成功结果的平滑偏差，2 张保留先验。
全部最终姿态通过位置、航向和倾斜门限；逐一核验了 100 个 PNG 的 RGBA 通道、尺寸与 manifest 一致，
KML 能解析，最长边不超过 1536。
原始统计保存在 [acceptance100_summary.json](acceptance100_summary.json)。

## 配置选择依据

最初 HAHOG/1024 的 10 张实时回放：特征提取中位数 2.467 s，定向任务中位数 3.819 s，
8 张 relative_chain、2 张 prior；先验发布只有 3/10 在 2 秒内，未达目标。
后续独立无并行 SfM 的特征基准中，HAHOG/1024 中位数 0.525 s；两次负载与运行时条件不同，
不能把所有提速都归因于换算法。完整 18 组、90 次特征测试及每张特征数见
[FEATURE_BENCHMARK.md](FEATURE_BENCHMARK.md) 和 [feature_benchmark.json](feature_benchmark.json)。

AKAZE/1024 虽快，但只有约 114–187 个特征；选择 1600 保留更多匹配点。
AKAZE/1600 的独立 10 张实时回放同样得到 8 张 relative_chain、2 张 prior，定向任务中位数 0.446 s，
先验发布最大 0.970 s。完整 100 张结果进一步确认该配置可用于本批影像。
不同相机、纹理、航高和电脑负载仍需重新测量；该结果不代表测绘精度。

## 回归和恢复

- ODM 环境 `run_live.bat --selftest`：SELFTEST OK。
- ODM Python：`python -m unittest discover -s realtime/tests -v`，44 项通过。
- Node：`node tools/check_viewer.cjs`，100 条记录、60 层上限、版本替换、去重、刷新、切换会话和 3 次重试通过。
- 对真实 smoke10 会话执行 `--resume`，未重复处理，退出码 0，manifest 的 SHA256 前后相同。
- 恢复测试覆盖原图消失但工作副本仍在、损坏参考图、原图/副本同时丢失、恢复后同源去重和覆盖版本。
- 原 `im_to_ground` 函数 AST 未变；1000 组随机计算、1000 组姿态/射线验证、KML 默认模板字节回归通过。
- 原样例静态配置指向的 `/data/longpath/` 不存在，使用实际 JPG/KML 夹具验证静态查看器。
  本机缺少原 CLI 的 `pyexif/astropy` 环境，所以未宣称完整旧 CLI 对真实 DJI 文件的端到端回归通过。

## 本批数据的精度限制

样例没有云台姿态和 RelativeAltitude。已按用户确认假设垂直向下，航向从 GPS 航迹计算；
首张无前序航迹时航向为 0°。地面高程按文档回退首张 GPS 高度减 30 m，即约 112.737 m。
这不是经过实测的地面高程，会影响足迹尺寸、B/H 参考帧选择和窗口重建成功率。
先验和回退状态均在 manifest 明示，不能把本次结果当作真实外方位或正射精度验收。
仍采用平地、忽略镜头畸变和局部 ENU 近似；M7 的滑动地图和底图合成未实施。

## 尺度修复复测（2026-11-13）

**实现和回归已完成，真实数据几何验收未通过。** 不再使用 GPS 高度减 30 米，
未知尺度时不出 PNG；像对定尺度、地面模型、首帧补定向、rev 递增、重投影和查看器已接入。
不能据此宣称整条航线已拼好。用户没有姿态数据，相机可能由 3D 打印支架固定；
安装方式、RTK/PPK 状态等仍未核实，程序没有补造这些参数。

### 实施和验证

- `pair_geometry.py`、`ground_model.py`、`synthetic.py` 和参考 18 项测试按原文件复制，
  SHA256 与参考文件相同，没有复制空 `__init__.py`。
- `config.py`、`pose.py`、`osfm_session.py`、`live_mosaic.py` 用 `PATCH.diff` 合并，
  保留 EXIF、tracking 等本机兼容处理。`footprint_enu` 已核实只用传入的地面高程，无需改动。
- `state.py` 保留无 PNG 与任意 rev 支持，补运行指标严格 JSON 校验；
  `report.py` 汇总新状态、航高、地面和接缝；查看器补状态、指标和任意 rev 替换检查；
  `tools/replay.py` 增加可选启动新服务、参数透传和结束统计，原只复制模式保留。
- 额外适配：接缝按两张实际 PNG 各自的姿态和绘制高度计算，任一端重画时更新，
  `work/<session>/pairs/*.npz` 原子保存方位向量用于恢复和独立复核。
  保留失败几何的标量诊断；后到的有效相对高度可替换临时估计；
  写入失败保持已发布图像与记录一致，损坏接缝缓存不终止恢复。
- 本机 `argmax(list(map(...)))` 已正确处理列表，未修改 ODM；详情见 [API_NOTES.md](API_NOTES.md)。
- 基线：旧测试 `Ran 44 tests ... OK`；参考目录 `Ran 18 tests ... OK`。
  最终 ODM Python `python -m unittest discover -s realtime/tests -v`：
  **`Ran 88 tests in 35.505s / OK`，无跳过**。包含真实 OpenSfM 坐标/两视图接口检查。
  日志：`work/fix_regression_final.log`。
- `run_live.bat --selftest`：`SELFTEST OK`。
  `node tools/check_viewer.cjs`：`PASS`，覆盖无 PNG、rev 7、60 层、旧版本、刷新、换会话和重试。
  浏览器实测 60 层、图例、地面/航高/接缝指标；服务运行期间无控制台错误。
  截图：`work/fix_viewer_running.png`。
- 用最终代码恢复 674 张新会话，`--resume --exit-when-idle 2` 退出码 0；
  manifest SHA256 前后均为 `379f6e78787d05cf4bb92360092ed83f191c3476e3cb5f5591b3d171322bb728`，
  没有重复处理或改写原实测结果。

### 674 张真实回放

使用 AKAZE/1600 默认参数，新会话 `scale_fix674_20261113`，未传任何高度参数：

```bat
python tools\replay.py --src D:\yancheng_compressed\wz_flight2 --dst D:\opendronemap\cesium\work\fix674_input --rate 1 --run-live --session scale_fix674_20261113 --port 8081 --odm-root D:\opendronemap\odm_win
python tools\validate_geometry.py --session scale_fix674_20261113 --output docs\scale_fix674_validation.json
```

回放退出码 0；验收脚本退出码 **1**，`accepted=false`。未调整几何门限或验收阈值。
完整回放日志在 `work/fix674_replay.log`；原始记录在
`output/live/scale_fix674_20261113/manifest.json`，地面模型在对应 `work/.../session.json`。
可复核摘要：[验收 JSON](scale_fix674_validation.json)、[每对诊断与分布](scale_fix674_diagnostics.json)。

| 项目 | 实测 | 文档要求 |
|---|---:|---:|
| 记录完成 / 有 PNG | 674 / 674 | 全部 |
| PNG 解码、RGBA、尺寸 / KML 解析 | 674 / 674 通过 | 正常 |
| `pair_aligned` + `pair_aligned_ref` | 392 + 22 = 61.42% | ≥80% |
| 已定向帧接缝中位数的跨帧中位数 | 5.254 m | ≤1.5 m |
| 同一分布 P90 / 最大值 | 21.618 / 86.895 m | P90 ≤3 m |
| 已记录的单个同名点最大残差 | 130.397 m | 报告实测 |
| 最终地面 / 来源 | 4.617 m / `sfm_seam` | 自动估计 |
| 最近 25 个地面样本 MAD | 22.105 m | 报告实测 |
| 全部贴图航高中位数 | 139.970 m | 目标对 126±8 m |

接缝统计涵盖 392 张 `pair_aligned`；参考帧补定向记录没有独立选中的前向像对。
398 条全部已存接缝均用缓存独立重算，与 manifest 一致。
另复核 467 个缓存像对（仅选匹配数等于内点数且至少 30 点，不重跑匹配）：
按 GPS 轨迹保守分类，沿向同向 294 对的中位误差为 5.376 m、P90 20.349 m；
横向反向 64 对为 5.347 m、P90 19.008 m。该分类不是测定的航带 ID，规则和不确定项在诊断 JSON。

最终其余状态：`prior_bias` 65、`prior_backlog` 185、`relative_chain` 2、
`pair_similarity` 2、`pair_similarity_ref` 2、`prior` 3、`skipped:error` 1。
215 张因积压跳过匹配，其中 30 张用 `prior_bias`，185 张用 `prior_backlog`。
唯一错误是 `X_006_00412` 写 manifest 时遇到 Windows 拒绝替换文件；该张先验 PNG 已生成。
原错误记录保留。最终代码已补至多 0.5 秒的瞬时文件占用重试与持久化失败回滚，错误注入测试通过。
这项异常处理在全量回放期间补入，原实测未重新跑一遍，不能声称全量已验证零错误。

| 耗时 / 延迟 | 中位数 | P90 | 最大值 |
|---|---:|---:|---:|
| 提取特征（458 张） | 348.8 ms | 445.4 ms | 1450.5 ms |
| 匹配（457 张） | 60.9 ms | 152.8 ms | 367.6 ms |
| 相对定向与像对几何（457 张） | 62.2 ms | 280.7 ms | 898.0 ms |
| 最近一次出图 | 99.9 ms | 401.7 ms | 1218.7 ms |
| 定向任务记时字段（含降级） | 421.6 ms | 753.5 ms | 2196.9 ms |
| 首条记录发布延迟 | 2.149 s | 7.293 s | 12.638 s |
| 最终记录 lag | 8.677 s | 86.674 s | 140.270 s |

`sfm_total` 不能解释为每张都实际完成 SfM；首条记录可能是无 PNG 的 `waiting_scale`。
总延迟还包含排队和状态发布，不等于表中算法耗时的简单相加。
确有持续积压，可另测较小 `feature_process_size`，但特征数下降可能损害匹配；
目前没有验证调小能解决问题，也未修改 watcher 或默认特征配置来凑验收。

### 目标照片与失败原因

| 照片 | 实际 PNG 航高 | 绘制地面 | 平均足迹宽×高 |
|---|---:|---:|---:|
| X_006_00048 | 137.003 m | 2.047 m | 123.624×82.370 m |
| X_006_00049 | 140.764 m | −1.226 m | 126.779×84.571 m |

GPS 水平基线 42.028 m，实际足迹沿基线方向重叠 43.01%（面积重叠 37.61%，两者不同）。
原来的约 25 m 空隙已变成重叠，但同名点接缝仍是中位 8.505 m、P90 10.844 m，不能算拼接合格。

全量运行中，49 对 48 的独立几何给出约 124–125 m 航高、地面 14.633 m；
48 却已采用 47 对 48 给出的另一姿态。`settle_pair` 不再调整已定向参考帧，
按两张实际姿态求得该对闭合地面 −20.384 m、横向残差约 6.718 m。
这说明通过单对门限的绝对姿态仍可能互不一致；不是本机适配丢失了内点或用错坐标。

参考 `GroundModel.reliable` 只检查至少 5 个样本，没有用离散程度判稳定；
已标稳定的 PNG 保留旧地面。662 个闭合地面观测中，297 个为负，
278 个横向残差绝对值大于 3 m，185 个 spread 大于 3 m，仍可进入模型。
这些是现有参考算法的证据与限制，未以改门限的方式隐藏。

另用最终代码把 48/49 单独回放到 `scale_pair48_20261113`：2/2 像对定向，
接缝中位 1.052 m、P90 1.956 m，沿向重叠 49.12%；但航高 142.914 / 143.399 m，
地面 −3.850 m，尺度仍未达标。[两张对照结果](scale_pair48_validation.json) 同样 `accepted=false`。
这次匹配 175 点，全量时为 177 点；不能把一次单对贴合好当成稳定、正确尺度的证据。

后续若继续改算法，应验证多帧姿态一致性、地面样本质量和稳定判定，
再重跑原阈值验收。真实姿态未知，本文没有给出实拍姿态角的精度结论；
无 DEM、无新增标定、无 GPS 时间同步校正，也没有把用户不确定的安装方式当成事实。

## 光束平差阶段 0：离线闸门（2026-11-14）

几何闸门通过，命令退出码 0；参考自检有一项 Windows 日志删除断言失败，不能写成 17 项全过。
本阶段只复制离线求解器和工具、核实接口并记录结果，未接入实时流水线。
完整输出见 [ba_offline_674.json](ba_offline_674.json)，源码核实见 [API_NOTES.md](API_NOTES.md)。

使用 ODM Python 3.12.9、NumPy 2.3.2，未安装依赖、未修改 ODM。
参考包原来多嵌套一层目录，已整理到 `realtime_ba_reference/`；内容未修改。
运行命令均在激活 `D:\opendronemap\odm_win\win32env.bat` 后执行：

```bat
cd /d D:\opendronemap\cesium\realtime_ba_reference
python -m unittest discover -s realtime/tests -t .
cd /d D:\opendronemap\cesium
python tools\ba_offline.py --session scale_fix674_20261113 --calibrate --output docs\ba_offline_674.json
```

### 参考文件与自检

| 原样复制的文件 | 参考与工程副本相同的 SHA256 |
|---|---|
| `realtime/window_ba.py` | `dbf481f3f6af6a752b471dcaed39e0b091f7e96dbf9cf8ca9b3a93897fca0aa9` |
| `tools/ba_offline.py` | `8e282ff4347082fc2882d383e48235e4ff16be738ba696011e177abe8fec9b1d` |

参考目录自检输出 `Ran 17 tests in 236.922s / FAILED (failures=1)`，退出码 1：
求解器 11 项和离线工具 1 项通过，日志 5 项中 4 项通过。
失败为 `test_publication_is_durable_without_rewriting_the_manifest`，
`test_state_journal.py:30` 的 `assertFalse(journal.exists())`。
此前恢复 5 条记录、5 条来源索引、manifest 含 5 条记录的断言均通过。

源码表明，测试保留原 `State` 实例及其打开的追加句柄，在同一进程新建 `resumed`；
新实例只能关闭自己的句柄。Windows 的文件删除受其他未共享删除的打开句柄限制，
参考 `compact()` 捕获并忽略删除的 `OSError`，因此日志仍在。
具体错误码未记录；没有观察到这 5 条记录丢失，但这不是真实进程退出后的崩溃恢复实验。
参考文件与测试均未修改。文件句柄语义另核对了
[Microsoft DeleteFile 文档](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-deletefilea)。
测试日志：`work/ba_stage0_reference.log`。

### 真实缓存像对结果

| 项目 | 实测 | 阶段 0 门限 |
|---|---:|---:|
| manifest 帧数 / 输入像对 | 674 / 398 | 报告输入规模 |
| 平差后像对中位数的中位数 | 0.151742 m | ≤1.5 m |
| 同一分布 P90 / 最大值 | 0.408947 / 2.575112 m | P90 ≤3 m |
| 已调整像对覆盖率 | 358/398 = 89.95% | ≥80% |
| 被成功调整的帧 | 385/674 | 不等于实时验收 |
| 求解成功次数 | 290/398 = 72.86% | 报告实测 |
| 最终航带地面 / 有效样本 | 7.777301 m ENU / 58 | 报告实测 |
| 航高：中位数 / P90 / 最大 | 131.338699 / 135.728701 / 139.523300 m | 报告实测 |
| 水平 GPS 偏移：中位数 / P90 / 最大 | 3.501051 / 8.413227 / 13.207727 m | 报告实测 |
| 求解耗时：中位数 / P90 / 最大 | 411.978 / 2820.120 / 4102.490 ms | 超过 200 ms 提醒线 |

拒解 108 次：`gps_shift` 67、`tilt` 25、`too_few_inliers` 14、`reprojection` 2。
391 个单对地面样本：中位数 7.172189 m、P90 33.124402 m、最大 92.228803 m。
48/49 的航高分别为 128.715763 / 128.750763 m，所用地面分别为
10.334431 / 10.787026 m ENU，满足目标范围。

`calibration.ok=true`，`k1=-0.006082125760898364`，使用最后 60 个已调整帧、23778 条观测；
标定前后 RMS 为 1.051903 / 1.051060 px。`|k1|<0.01`，不改变默认 `ba_k1=0.0`。
标定仅附加诊断，闸门仍是 `k1=0` 的求解结果，工具未自动核验多航向连接是否充分。
水平 GPS 偏移中位数超过 3 m，提示需关注镜头标定与绝对位置偏差；不能只凭接缝良好宣称绝对定位准确。

统计口径：每个像对先取同名点距离的中位数，再统计跨像对分布；平差前 398 对、
平差后 358 对并非完全相同集合。`adjusted_pair_fraction` 分母为 398 个已有缓存像对，
不是全部 674 帧；未补做旧会话缺失的匹配。`agl_m` 及目标航高采用 GPS 中心 z 减该帧地面，
并非优化后 C_z 减地面；`gps_shift_m` 仅含 XY。最终地面使用最近最多 60 个样本，
每帧保留其最后被接受时的地面。`solve_ms` 不含输入、构建 tracks、标定与贴图，不能当作端到端延迟。
离线运行日志：`work/ba_stage0_offline.log`；后续实时接线和全量回放仍需独立验收。

### 阶段 1–7 的实现与回归

已接入追加日志、每相机 BA 引擎、真实特征下标和轨迹缓存、每张贴图的地面与重绘、
恢复、积压策略、报告与查看器。参考求解器、离线工具、4 个参考测试/夹具文件均原样保留，
6 个文件的 SHA256 全部相同，明细在 `work/ba_reference_sha256.json`。
固定高度与 OPK 路径保留；未安装依赖，未修改 ODM，也未调整任何求解或验收门限。

阶段 1 合并时修复了参考日志在 Windows 的句柄问题：使用标准库 `ctypes/msvcrt` 打开
带 `FILE_SHARE_DELETE` 的持久句柄，追加仍 flush + fsync，保留至多 0.5 秒占用重试。
没有修改参考测试。原样日志 5 项和状态/恢复回归共 23 项通过（0.992 s），
400 条之后每次发布小于 20 ms 的原断言通过；日志 `work/ba_stage1_state.log`。
阶段 3 几何/地面/状态回归 30 项通过，阶段 4 模拟接口 13 项通过；
真实 OpenSfM 坐标和内点 ID 接线 2 项通过（11.257 s），日志 `work/ba_stage4_api.log`。

新增工作流测试覆盖：无高度无姿态时 BA 接缝中位数小于 1 m、旧贴图 rev 更新、
逐帧地面、固定地面、OPK 默认不调用 BA、恢复引擎、连接点缺失/损坏、特征重提失效、
弱当前帧不误标 BA、拒解保留旧贴图、超过窗口大小的待处理任务恢复、积压不补画待处理先验、
已接受 BA 后绘图失败仍保持姿态/地面一致。缓存整包验证后才修改引擎。

最终在 ODM 环境执行 `python -m unittest discover -s realtime/tests -v`：
**`Ran 138 tests in 127.916s / OK`，无跳过**（原 88 项、参考 17 项、另外新增 33 项）。
原函数 AST、1000 组坐标计算及旧 KML 模板字节回归均通过；`output/img2kml.py` 未修改。
日志 `work/ba_regression_final.log`。首轮两个旧回归因找不到 Git 报错；ODM 的环境脚本覆盖了 PATH，
只在测试子进程追加 `D:\software\git\Git\cmd` 后完整重跑通过，未改测试断言或 ODM 脚本。

`run_live.bat --selftest` 退出码 0，打印 `numpy_version: 2.3.2` 与 `SELFTEST OK`，
日志 `work/ba_selftest.log`。`node tools/check_viewer.cjs` 通过，包含同一次 BA 更新多张旧图层。
报告/回放/验收工具 9 项回归通过；真实浏览器与全量回放结果单独记录。
