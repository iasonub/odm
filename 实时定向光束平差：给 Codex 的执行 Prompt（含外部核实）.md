# 实时定向光束平差：给 Codex 的执行 Prompt（含外部核实）

**结论：可以做光束平差，没有 OPK 不是障碍；但在这批数据上，“自由三维平差 + GPS 约束”会发散，必须改成“地面平面约束的滑动窗口光束平差”，地面高度由整条航带的累计视差给出。**

- 上一轮接缝没有达标，原因在我上一版方案：单个像对给出的俯仰和航高可以互相替代（1° 俯仰 ≈ 5% 航高），不是 Codex 执行有问题。
- 实时积压的主因是 `state.py` 每次发布都重写整个 manifest（674 条时每次 136 ms，每张图 4–6 次）。
- 我手上没有真实同名点，真实效果要靠压缩包里的离线工具 `tools/ba_offline.py` 先验证。
- 使用顺序：① 把 `realtime_ba_reference.zip` 解压到 `D:\opendronemap\cesium\realtime_ba_reference\`，这一步是**必需的**；② 把下面的 Prompt 整段交给 Codex；③ **阶段 0 的 gate 不通过时，Codex 必须停下**，你把 `docs\ba_offline_674.json` 发回给我。
- 联网核实的结果：OpenSfM 相关的事实基本成立。有两处要修正我原来的说法：pybundle 其实有按点的位置先验 `AddPointPrior(..., has_altitude_prior)`，可以近似表达“点的高程约束”，所以“pybundle 表达不了”的说法要收窄；另外上游 main 分支只在全局 `Bundle` 中加 up-vector 先验，局部 BA 不加。两处都不改变方案，Prompt 里已改了措辞。

## TL;DR

- 能做光束平差，缺 OPK 不影响。但要用“地面平面约束 + 航带累计视差定地面高度”的滑动窗口平差，求解器用 numpy 自写，不能用自由三维平差或 pybundle。
- 上一轮失败有两个原因：一是单像对的俯仰和航高退化，这是上一版方案的缺陷；二是 `State.publish` 每次全量重写 manifest，导致积压，215 张图被跳过匹配。修复办法是窗口平差加追加式日志。
- 先解压参考实现，跑完 17 项自检，再跑离线工具；阶段 0 的 gate 不过就停。全部完成后，674 张回放要达到：`ba_window` ≥80%，接缝中位数的中位数 ≤1.5 m、P90 ≤3 m，`prior_backlog` ≤2%。

## 对 Codex 分析文档的评价

**对的部分（我已对照 OpenSfM 源码核实，联网复核见“核实结果”）：**

1. `ba_helpers.cc` 在 `orientation_prior` 下对每个 shot 加 `AddAbsoluteUpVector(..., std_dev = 1e-3)`；`auto` 模式下，点数 <3 或点共线时回退到 `orientation_prior`。所以项目配置的 `orientation_prior + vertical` 会把相机锁成正下视，改成 auto 后在直线航段上仍会选回它。
2. `reconstruct_from_prior()` 不调用 bundle。
3. `Session.orient` 的窗口分支只返回新图的 `C/R_wc`。
4. `_georeference_pair` 选中单应解时只写了 `rel.R`，没有同步 `rel.t`。
5. `window_without_attitude=False` 导致无 OPK 的影像进不了窗口重建。这是我上一轮的设计：OpenSfM 起始像对要求 ≥30% 的 track 不能被纯旋转解释，这台相机在 44% 重叠下过不了。
6. 上游 pybundle 确有 `add_point_projection_observation`、`add_rig_instance_position_prior`、`add_absolute_up_vector`、`add_point_prior`、`add_absolute_tilt/roll/pan` 等接口。

**不够的部分：** Codex 建议“用 pybundle 做带 GPS 软约束的 BA、不再锁正下视”，这碰不到真实的失败原因。

- **R1 俯仰–航高退化：** Δθ = p − B/H，本数据 p≈0.333，1° 俯仰 ≈ 5% 航高（约 6.6 m）。在 44% 重叠下，能把两者分开的透视信号只有约 0.4 px/度，而且形式上和径向畸变一样。
- **模拟结果：** 自由三维平差在单条航带上会漂，地面高度跑到 −20～−36 m，相机被推离 GPS 十几个 σ；k1=−0.04 未标定时，航高偏差约 8–12%。

**为什么不用 pybundle：**

- 第一，它无法在没有 OpenSfM 的环境里做单元测试。
- 第二，本机 3.6.2 的接口是否与上游一致还没核实。
- 第三，方案需要的约束组合是“地面高度由外部给定、作为常量，连接点约束在该平面上，并用 Huber 处理地物外点”。核实发现 pybundle 有 `AddPointPrior(id, position, std_deviation(Vec3), has_altitude_prior)`，给 xy 很大的 σ、z 取 0.15 m 可以近似实现，所以“完全表达不了”的说法不准确。但要先知道每个点的平面坐标作为先验中心，平面高度也只能作为常量；外部给定的航带高度、按帧切换锚点、拒解回退，都得在 Python 侧另行管理。综合起来，自写 numpy 求解器（约 6n 维 Schur 约化系统）更可控，也符合“只用标准库和 ODM 已有包”的约定。

**上一轮为什么失败（上一版方案的缺陷）：**

- 上一版用单像对的地面法线定倾斜，用“接缝闭合高度”定地面。相邻像对给同一张图的姿态差可达 5°，地面样本 MAD 达 22 m。
- 证据：48 已采用 47–48 对给出的姿态，49–48 对给出航高 124–125 m、地面 14.633 m，两者按实际姿态闭合出 −20.384 m 的地面。
- 我上一轮的模拟用了真值相对定向，所以没暴露这个问题。

## 给 Codex 的 Prompt

~~~text
# 任务：在实时定向流水线中实现“地面平面约束的滑动窗口光束平差”（无 OPK 影像），并修复 manifest 写放大导致的积压

请全程用中文交流。先完整阅读本 Prompt 和 AGENTS.md，列出计划后再动手。每个阶段单独提交（commit），提交信息写明阶段号。

## 0. 必须遵守的约定（来自 AGENTS.md）
- 不修改 ODM 源码或安装目录；不向 ODM 环境 pip install；依赖只用标准库和 ODM 已有的包（numpy 可用）；测试用 unittest。
- OpenSfM 只在唯一的工作线程里调用。
- 保留 output/img2kml.py 原有 CLI。HTTP 只监听 127.0.0.1。
- 本机 OpenSfM 源码（D:\opendronemap\odm_win\SuperBuild\install\bin\opensfm\opensfm）优先于本文写的 API 签名，有差异写入 docs/API_NOTES.md。
- 测试命令：在 D:\opendronemap\cesium 目录、ODM 环境下运行 `python -m unittest discover -s realtime/tests -v`；自检命令 `run_live.bat --selftest`。

## 数据事实
- Windows；工程根 D:\opendronemap\cesium\；ODM 3.6.2 官方 Windows 安装包。
- 样例 D:\yancheng_compressed\wz_flight2：674 张，ShareUAV S6100_X_40，2388×1592，40 mm 全画幅，f≈2653.3 px，tan 半视场 0.45×0.30。
- 有 GPS；无 OPK；无相对高度。相机可能由 3D 打印支架固定；安装方式、RTK/PPK 状态未核实。
- 上一轮会话 scale_fix674_20261113 验收未通过：
  - pair_aligned+pair_aligned_ref = 61.42%；
  - 接缝中位数的跨帧中位数 5.254 m，P90 21.618 m；
  - 地面 MAD 22.105 m；
  - 215 张因积压跳过匹配；
  - 最终记录 lag 中位 8.677 s、P90 86.674 s。

=====================================================================
① 需要修改的具体文件路径和方法名称
=====================================================================
参考实现目录：D:\opendronemap\cesium\realtime_ba_reference\（用户已解压 realtime_ba_reference.zip）

【原样复制（复制后逐个核对 SHA256，必须与参考目录一致；不得修改）】
- realtime/window_ba.py（新增，仅 numpy）← realtime_ba_reference/realtime/window_ba.py
- tools/ba_offline.py（新增）← realtime_ba_reference/tools/ba_offline.py
- realtime/tests/synthetic_ba.py、test_window_ba.py（11 项）、test_state_journal.py（5 项）、test_ba_offline.py（1 项）
- 参考目录里的空 __init__.py 不要拷进工程

【合并（不要整文件覆盖）】
- realtime/state.py：按 realtime_ba_reference/STATE.diff（+70/−7）与本机当前文件合并
  - State.__init__(session, directory, resume=False, compact_interval_s=5.0)
  - State.publish → 持久化改为 _append(record, source)
  - 新增 compact()、close()、_replay_journal()
  - 新增只读函数 load_manifest(directory)

【修改】
- realtime/config.py::Config：追加 ba_* 与 state_compact_interval_s 字段（见④）
- realtime/pose.py：
  - Rel 追加 i_ref、i_new、chain；
  - GEOREFERENCED 加入 "ba_window"
- realtime/pair_geometry.py::estimate_pair_geometry：候选里保存 cand["t_rel"] = tc
- realtime/ground_model.py::GroundModel：
  - 新增 set_estimate(value, n_pairs)，来源名 "ba_chain"；
  - reliable 判定改写；
  - to_json/from_json 支持该来源
- realtime/osfm_session.py：
  - Session._georeference_pair（写 i_ref/i_new，单应解同步 t）
  - Session.orient（写 rel.chain）
  - 新增 Session.ba_engine(focal_px)
- realtime/live_mosaic.py：
  - run()：构造 State 时传 compact_interval_s，finally 中调用 state.close()
  - 定向分支：在 decide_ex(...) 之后、settle_pair(...) 之前接入平差
  - render() 增加 ground 参数
  - publish_tile / reproject_stale / refresh_seam 改用每张贴图自己的地面
  - 新增 footprint_shift_m(tile, pose, ground)、save_tracks(...)
  - restore_work：恢复时重建平差引擎
  - 积压策略：新增“先省显示再省几何”
- realtime/report.py::load_summary、tools/replay.py::print_summary、tools/validate_geometry.py：读取前先用 state.load_manifest 回放日志
  - validate_geometry 的状态统计加入 ba_window，验收规则更新（见③阶段 6）
  - replay 的结束统计加入平差接受率
- realtime/odm_env.py::selftest：打印 numpy 版本
- output/viewer.html + tools/check_viewer.cjs：ba_window 图例与指标；一次平差后多张已有贴图 rev 递增并替换

【测试】
- 参考目录 17 项原样加入
- realtime/tests/test_worker_flow.py 扩展（见③阶段 7）
- test_state.py、test_resume.py：持久化断言改写
- test_candidates / test_decide / test_session_fallback 等：因 Rel 新字段或新状态需要调整的断言，按新行为改，不得放松参考测试的阈值

【文档】
AGENTS.md、docs/API_NOTES.md、output/README.md、docs/BENCHMARK.md、docs/BROWSER_CHECK.md

=====================================================================
② 原逻辑的问题分析与修改目标
=====================================================================
R1 俯仰–航高退化（主因，是上一版方案的缺陷，不是你的实现问题）
- 两张近似正下视的影像之间，“第二张相对多俯 Δθ”和“地面离得更近”在一阶上都是整幅影像的均匀平移：Δθ = p − B/H（p 为归一化影像位移，本数据 p≈0.333）。
- 结果是 1° 俯仰 ≈ 5% 航高（约 6.6 m）。
- 能把两者分开的只有透视项。在 44% 航向重叠下重叠带只有 0.27（归一化）宽，分离信号约 0.4 px/度，而且与径向畸变的形式相同（k1 的等效相对俯仰约 0.67·k1 弧度）。
- 所以单个像对给出的沿航向倾斜和航高不可靠。上一轮恰恰用单像对的地面法线定倾斜、用“接缝闭合高度”定地面，于是相邻像对给同一张图的姿态差到 5°、地面样本 MAD 22 m。
- 可靠的量是：像对间的二维位移（视差）、相对旋转、尺度比、横向视差梯度（对应横滚）。

R2 实时积压
- state.py::State.publish 每次都 _save()：把全部记录以 indent=2 重写并 fsync。
- 实测耗时：100 条 0.62 MB / 24 ms；674 条 4.18 MB / 136 ms；3000 条 18.6 MB / 525 ms（追加一行日志 <1 ms）。
- 每张图有 4–6 次发布，674 条时每张图 0.5–0.8 s 花在写 manifest 上。这是 lag 随会话增长、215 张被跳过的主因。
- 航向重叠 <50% 时只有相邻帧重叠，跳帧会断链，平差尤其不能容忍。

R3 GroundModel.reliable 只看样本数（≥5），不看离散度；而单像对地面样本本身不可靠（R1）。

R4 实现缺口（你上一份分析文档里指出的，已核实成立）
- 它们是“接不上 OpenSfM 窗口重建”的原因，不是接缝 5 m 的原因：
  (a) reconstruct_from_prior 只复制先验位姿、重新三角化、着色，不调用 bundle；
  (b) Session.orient 的窗口分支只返回新图的 C/R_wc；
  (c) _georeference_pair 选中单应解时只写了 rel.R，rel.t 未同步。
- 另外：align_method=orientation_prior 时，ba_helpers.cc 对每个 shot 加 AddAbsoluteUpVector(std_dev=1e-3)，把相机锁成正下视；auto 模式下点数 <3 或共线（最大/中间特征值比 >5e3）时也回退到 orientation_prior，直线航段必中。
- 本方案不碰 OpenSfM 窗口重建分支和这项配置，有 OPK 的数据仍走原路径。

为什么不用 pybundle：
- 不能在没有 OpenSfM 的环境里做单元测试；
- 本机 3.6.2 接口未核实；
- add_point_prior 虽可近似“点的高程先验”，但外部给定的航带地面高度、Huber 外点、锚点管理与拒解回退都要在外部实现。
- 所以平差求解器用 numpy 自写（已在参考实现中完成）。
- 另外，自由三维平差（地面也当未知数）在单航带模拟里会漂：地面 −20～−36 m，相机被推离 GPS 十几个 σ。

修改目标：
- 无 OPK 的影像每来一张，做一次“地面平面约束的滑动窗口光束平差”。
- 地面高度由航带累计视差（chain_ground）给出。
- 平差结果同时更新窗口内旧贴图（超过容差才重画）。
- manifest 改为追加式日志 + 定期压缩。

非目标（不要做）：
- 不修改 ODM/OpenSfM；
- 不使用 pybundle；
- 不在线估计畸变；
- 不做 DEM / Cesium 世界地形；
- 不做全局闭环平差；
- 不改 OPK 相机的现有路径；
- 不调松任何门限或验收阈值。

已验证（合成模拟，参考实现 17 项测试通过；拷进工程副本后与原有参考测试一起 35 项全过）：
- 合成航线：航高 126 m、基线 42 m、旁向 60 m；逐帧姿态抖动 横滚1.5°/俯仰1°/偏航1°；安装倾角 俯仰3° 横滚−2°；k1=−0.04 未建模；GPS 噪声 0.5/1.0 m；像点噪声 1 px；每对 180 个成簇匹配；8% 地物 1–10 m。
- 接缝 = 相邻贴图按各自位姿和地面高度投影后同名地面点的距离，单位 m，中位数/P90：

| 场景 | 同航带 | 跨航带 | 备注 |
|---|---|---|---|
| 现有像对方案（相对定向由带噪匹配估计） | 1.9–2.0 / 2.8–3.6 | 4.0–4.2 / 5.6–5.7 | 单对航高 113–121 m（真值 126） |
| 平差，3 条×10 张 | 0.13–0.18 / 0.23–0.25 | 0.17–0.18 / 0.24–0.26 | 倾斜误差中位 0.24–0.51°，地面偏差 −0.8～−1.4 m |
| k1=−0.08 | 0.20–0.21 / 0.27–0.34 | 0.23–0.25 / 0.30–0.34 | |
| 相机朝后安装 | 0.14 / 0.20–0.23 | 0.16–0.20 / 0.25–0.29 | |
| 安装倾角 8°/5° | 0.18–0.21 / 0.25–0.41 | 0.22–0.25 / 0.31–0.43 | 地面偏差 −3.6～−4.3 m（倾斜的二阶效应） |
| 镜头已标定、姿态平稳 | 0.08–0.09 / 0.11 | 0.11–0.12 / 0.13–0.14 | 单次求解 39–42 ms |
| 5 条×16 张（80 张） | 0.14–0.15 / 0.22–0.24 | 0.16–0.18 / 0.22–0.23 | 79/80 次求解被接受 |
| 80 张、每 5 帧漏 1 帧 | 0.14–0.17 / 0.29–0.30 | 0.20–0.27 / 0.42–0.85 | 55–58/64 接受 |
| GPS 噪声 1.5/2.5 m、25% 地物至 15 m、5% 错配、姿态抖动 3° | 0.13–0.35 | 0.17–0.36 | 均通过 |

- 单次求解（8 自由 + 至多 8 锚点，约 1000–1500 点）：姿态平稳时约 40 ms，畸变未标定时 90–150 ms（纯 numpy）。
- 求解器在小问题上与 scipy least_squares 的最优代价和位姿逐位一致。
- 离线 k1 标定：3 条不同航向航带 30 张，真值 −0.04/+0.03/0 恢复为 −0.0403/+0.0294/−0.0001。
- k1 不标定时接缝仍然好，代价是相机中心相对 GPS 有 2–9 m 的系统偏移，绝对位置有 2–5 m 的整体偏差。

未验证（必须如实对待）：
- 真实同名点上的效果；
- 与 osfm_session.py / live_mosaic.py 的接线；
- 坡度 >1% 的测区（单一水平面假设，模拟里 3% 坡度会被拒解）。

=====================================================================
③ 详细的修改步骤与边界条件
=====================================================================
—— 阶段 0：离线闸门（不改实时代码，约十分钟）——
1. 在 realtime_ba_reference 目录运行 `python -m unittest discover -s realtime/tests -t .`，期望 `Ran 17 tests ... OK`（约 1 分钟，只需 numpy）。
2. 把 window_ba.py、ba_offline.py 原样复制进工程，核对 SHA256。
3. 运行：
   `python tools\ba_offline.py --session scale_fix674_20261113 --calibrate --output docs\ba_offline_674.json`
4. 闸门：平差后接缝中位数的中位数 ≤1.5 m、P90 ≤3.0 m、平差覆盖的像对比例 ≥0.8。退出码 0/1/2 = 达标/未达标/输入错误。
5. **若 gate 未通过：立即停止，不做后续任何阶段。** 把以下内容写进 docs/BENCHMARK.md 并回报用户：
   - JSON 全文；
   - solves 的拒绝原因分布；
   - ground 的单对高度分布；
   - targets（X_006_00048/49）的航高与地面。
6. 若通过：记录 ground.height_enu、agl_m、calibration.k1。|k1| ≥ 0.01 时在回报里建议把 ba_k1 设为该值（不要自行改默认值）。
自检：退出码为 0，docs\ba_offline_674.json 存在且为合法 JSON。

—— 阶段 1：realtime/state.py 追加式日志 ——
1. 按 STATE.diff 与本机 state.py 合并：
   - 新增 manifest.journal.jsonl；
   - publish() 的校验和内存更新不变；
   - 持久化改为 _append(record, source)：写一行 JSON + flush + os.fsync；失败则回滚内存，语义仍是“只让读者看到已落盘的发布”；
   - 距上次 ≥ compact_interval_s 时 compact()：用原 _save() 重写 manifest.json，然后删除日志；
   - close()：有未压缩内容就 compact；
   - resume=True 时先读 manifest.json，再 _replay_journal() 回放 seq 更大的行，遇到残缺的最后一行（断电）即停止；
   - 新会话发现已有 manifest 或日志时抛 FileExistsError。
2. live_mosaic.run() 构造 State(..., compact_interval_s=cfg.state_compact_interval_s)，并在 finally 里调用 state.close()。
3. 在 state.py 加只读的 load_manifest(directory)：manifest.json + 回放日志。validate_geometry.py、report.py::load_summary、replay.py::print_summary 改用它。
4. test_state.py、test_resume.py 中“每次发布后 manifest.json 立即包含该记录”的断言，改为“日志或 manifest 中包含；close()/resume 后 manifest 完整”。
边界：
- Windows 上日志追加与 manifest 替换都要处理文件被占用（PermissionError），保留现有至多 0.5 s 的重试；
- 残缺最后一行只可能是未确认的写入，丢弃后不报错；
- 压缩时先写临时文件并 fsync，再 os.replace，替换成功后才删日志。
自检：test_state_journal.py 5 项通过；400 条之后每次发布 <20 ms（测试断言）。

—— 阶段 2：realtime/config.py ——
按④追加字段，默认值逐字照抄。

—— 阶段 3：pose.py / pair_geometry.py / ground_model.py ——
- Rel 追加 i_ref: object = None、i_new: object = None（内点的 OpenSfM 特征下标）、chain: bool = False；GEOREFERENCED 加入 "ba_window"。
- estimate_pair_geometry 候选里同时保存 cand["t_rel"] = tc。
- GroundModel.set_estimate(value, n_pairs)：
  - 来源名 "ba_chain"；
  - 固定来源（--ground-alt、DJI 相对高度）不被覆盖；
  - reliable = 固定来源，或 ba_chain 且 n_pairs ≥ stable_pairs；
  - to_json/from_json 支持该来源。

—— 阶段 4：realtime/osfm_session.py ——
- _georeference_pair：两视图求解成功（rel.R is not None 且内点数 ≥ min_rel_inliers）时，写 rel.i_ref = ri[index]、rel.i_new = ni[index]；失败的像对不提供连接点（保持 None）。选中单应解时同时写 rel.t = geom["t_rel"]。
- orient：rel.chain = (ref == candidates[0]) and abs(capture_time 差) <= cfg.strip_gap_s。
- 新增 ba_engine(focal_px)：惰性创建并缓存；不同焦距的相机混飞时，按 camera 键各建一个引擎。
- OpenSfM 窗口重建分支和 orientation_prior/vertical 配置保持不动。

—— 阶段 5：realtime/live_mosaic.py（核心接线，伪代码见④）——
- 在 decide_ex(...) 之后、settle_pair(...) 之前接入平差。
- 平差接受时：
  - 不调用 settle_pair；
  - 单像对结果不再改参考帧姿态，单像对“闭合地面”也不再喂给 GroundModel。
- 平差被拒时：现有流程不变，record["msg"] 追加拒绝原因。
- 每张贴图有自己的地面高度：
  - render() 接收 ground；
  - publish_tile、reproject_stale、refresh_seam 一律使用 tile.get("ground")，为 None 时才用 sfm.ground.value；
  - ground_used 记录实际绘制所用的值。
- footprint_shift_m(tile, pose, ground) = ‖ΔC_xy‖ + 航高 × 旋转角(弧度) + 0.5×|Δ地面|，相对 tile["drawn"] 和 tile["ground_used"] 计算；新图自身总是绘制。
- 已是 ba_window 的帧，不再被 settle_pair 或后续单像对结果覆盖（is_georeferenced 已包含它）。
- 恢复（restore_work）：
  - 按到达顺序 engine.add_frame(...)；
  - 状态为 ba_window 的帧直接写回 engine.frames[name].update(R=..., C=..., adjusted=True, ground=记录的 ground_alt_enu)；
  - 再读 tracks/<stem>.npz 逐对 add_pair；
  - tracks 文件缺失或损坏只影响该帧的连接点，不终止恢复。
- 积压策略：保持上一轮的两级降级，新增“落后时先省显示再省几何”：
  - lag > max_lag_s 时，入库阶段不画 rev 0（记录照发），reproject_stale 每轮上限降为 1；
  - 只有 lag > backlog_skip_factor × max_lag_s 且地面可靠时，才跳过匹配。

—— 阶段 6：配套 ——
- report.py、validate_geometry.py：
  - 状态统计加入 ba_window；
  - 验收改为：地面来源 ∈ {ba_chain, argument_enu, absolute_minus_relative}；ba_window 占比 ≥0.8；接缝统计覆盖 ba_window 帧；48/49 航高与地面范围不变；
  - 新增积压检查：prior_backlog 占比 ≤2%；
  - 报告 timing_ms.ba、ba.gps_shift_m 的分布。
- viewer.html + check_viewer.cjs：ba_window 图例与指标；一次平差后多张已有贴图 rev 递增并替换。
- replay.py：结束统计加入平差接受率。
- odm_env.py::selftest：打印 numpy 版本。
- 更新文档 AGENTS.md、docs/API_NOTES.md、output/README.md、docs/BENCHMARK.md、docs/BROWSER_CHECK.md。

—— 阶段 7：测试 ——
- 参考目录 17 项原样加入。
- test_worker_flow.py 扩展：FakeSession 的匹配带特征下标和 chain。断言以下各项：
  - 无高度、无姿态时，状态集合为 {ba_window}（允许首帧例外）；
  - 发布贴图的接缝中位 <1.0 m；
  - 每张图各自的 ground_alt_enu；
  - 平差后旧贴图 rev 递增；
  - --resume 后引擎重建，且继续为 ba_window；
  - 平差被拒时回退到原状态，已发布贴图不变。
- 其余因 Rel 新字段或状态新增而需调整的断言按新行为改，不得放松参考测试的阈值。

—— 阶段 8：真实回放 ——
- 新建会话重放 674 张（命令同 BENCHMARK），再跑 validate_geometry.py。
- 结果按原表格格式追加到 docs/BENCHMARK.md。未达标就如实写明，并附每帧 ba 诊断的分布。

—— 边界条件（全部要处理并有测试或明确说明）——
- 首帧无像对 → 不平差，waiting_scale 逻辑不变。
- 第 2 帧起即可平差：2 张窗口时地面高度只有一个样本，误差约 5%/度；随后各帧在窗口内被重解，并按 ba_redraw_tol_m 重贴。
- 航带首帧的参考是上一航带末帧（chain=False，不进地面统计）。
- 漏帧 → 链断开，新链重新累计，锚点仍可用。
- 连接点不足 20 个的帧退出窗口、保留原位姿，不阻塞窗口。
- 平差被拒 → 所有帧保持原状，不发布任何半成品。
- 固定地面来源优先于航带高度。
- 有 OPK 的相机默认不走平差（ba_with_attitude=False）。
- 特征下标只在同一 DataSet 内有效：恢复时必须用同一份特征文件；特征重提后，旧 tracks 作废。
- TrackStore 丢弃含同一影像两个特征的 track。
- 发布内容必须是合法 JSON：numpy 标量/数组、inf、NaN 不得进入 record。
- Windows 上日志追加与 manifest 替换都要处理文件被占用，保留现有至多 0.5 s 的重试。
- 平差耗时计入 timing_ms.ba；持续 >200 ms 时要报告，不要靠调小窗口蒙混。
- 单一水平面假设：坡度 >1% 或大面积高差的测区不在本次范围。此时平差会因重投影/GPS 门限被拒，并自动回退。
- 相机中心发布用平差后的 C，偏离 GPS 属预期；ba.gps_shift_m 持续 >3 m，提示镜头未标定。

—— 验收（达不到时不得调松门限或验收阈值，如实报告分布与原因）——
- 阶段 0 的 gate 通过；
- 全部单元测试通过（原 88 项 + 参考 17 项 + 新增）；
- run_live.bat --selftest、node tools/check_viewer.cjs 通过；
- 674 张回放：
  - prior_backlog ≤2%，ba_window ≥80%；
  - ba_window 帧接缝中位数的中位数 ≤1.5 m、P90 ≤3 m；
  - 48/49 航高 126±8 m、地面 4–21 m；
  - 最终记录 lag 中位数 ≤3 s。

—— 回报内容 ——
- 每阶段的提交号与测试输出摘要；
- 与本机 OpenSfM 的 API 差异（已写入 API_NOTES.md）；
- 阶段 0 JSON 的要点（ground、agl_m、k1、拒绝原因）；
- 阶段 8 的验收表；
- timing_ms.ba 与 ba.gps_shift_m 的分布；
- 所有未达标项及原因。

—— 不要做的事 ——
- 不改参考文件（window_ba.py、ba_offline.py、参考测试）；
- 不调松门限/阈值；
- 不用 pybundle；
- 不在线估计 k1；
- 不碰 OpenSfM 窗口重建分支与 orientation_prior 配置；
- 不向 ODM 环境安装包；
- 阶段 0 未通过时不继续。

=====================================================================
④ 修改后的代码伪代码或关键片段
=====================================================================
【window_ba.py 公开接口（逐字，参考实现已完成，只读）】
```python
DEFAULTS = dict(sigma_px=1.5, huber_px=2.5, sigma_gps_xy=1.0, sigma_gps_z=2.0, sigma_ground_m=0.15,
                sigma_height_m=0.01, huber_ground=1e6, sigma_tilt_deg=5.0, sigma_k1=0.0, max_iterations=10,
                min_points=30, min_obs_per_camera=20, max_rms_px=4.0, max_tilt_deg=25.0, max_gps_sigmas=12.0,
                min_agl_m=5.0, max_agl_m=3000.0)
ENGINE_DEFAULTS = dict(window=8, max_anchors=8, min_shared=15, k1=0.0, mount_history=30)

def solve_window(R, C, free, gps, cam, pt, xy, focal_px, ground, cfg=None, sigma_xy=None, sigma_z=None,
                 mount=(0.0, 0.0), points=None, k1=0.0) -> dict
    # R (n,3,3) 世界->相机, C (n,3) ENU; free (n,) bool, False=锚点; cam/pt (M,) 观测的相机/点下标; xy (M,2) 归一化像点 (b_x/b_z, b_y/b_z)
    # 返回 ok, reason, R, C, points, ground, k1, rms_px, median_px, inlier_ratio, iterations, tilt_deg, down_xy,
    #      gps_shift_sigmas, inliers_per_camera ...；reason ∈ too_few_cameras / too_few_points / bad_input / not_finite /
    #      points_behind_camera / reprojection / too_few_inliers / tilt / gps_shift / agl_range

class TrackStore:            # (影像, 特征) 观测上的并查集；一条 track = 一个地面点
    add_pair(image_a, features_a, xy_a, image_b, features_b, xy_b)
    connected(image) -> {other: 共享 track 数}
    window(images) -> cam, pt, xy      # 只保留被 ≥2 张窗口影像看到的 track；同一影像出现两个不同特征的 track 视为错配并丢弃

def similarity_shift(xy_ref, xy_new, rounds=3) -> (shift(2,), a, phi_deg, inlier_ratio) | None   # shift = 内点质心位移
def chain_ground(samples, max_pairs=60) -> (height | None, pairs_used)                          # samples: (B, |shift|, 相机高)

class BaEngine:
    __init__(focal_px, cfg=None, engine=None)
    add_frame(name, gps, R, sigma_xy=None, sigma_z=None)     # R = 当前最好的姿态（任意来源）；按到达顺序调用
    set_attitude(name, R)                                    # 尚未平差的帧可以换更好的初值
    add_pair(ref, name, features_ref, xy_ref, features_new, xy_new, chain=False)   # 内点匹配；chain=True 表示时间最近的同航带参考帧
    ground() -> (height | None, pairs)
    solve(ground=None) -> dict(ok, reason, ground, ground_pairs, changed={name: (R, C, ground)}, rms_px, iterations,
                               n_points, n_obs, n_cameras, n_free, mount, gps_shift_m)   # ok=False 时不改任何状态
    calibrate(names=None, sigma_k1=0.1, max_iterations=60) -> dict(ok, k1, rms_px, rms_px_before, ...)   # 仅离线
    # 属性：frames[name] = dict(gps, R, C, adjusted, ground, sigma)；order；samples；mount
```

模型要点：
- 未知数：自由相机的旋转与中心、连接点三维坐标；地面高度 h 不是未知数。
- 代价项：
  - 重投影：σ=1.5 px，Huber 2.5σ；
  - GPS：σ_xy=1.0 m、σ_z=2.0 m；
  - 点到平面 z=h：σ=0.15 m；
  - 倾斜先验：相对安装偏置（已接受解的滑动中位数），σ=5°。
- 求解：LM，点做 Schur 消元（约 6n 维稠密约化系统），左乘扰动 R ← exp(δω)R，IRLS 鲁棒权。
- 窗口：最新 8 张自由；与它们共享 ≥15 个连接点、已平差过的更早影像最多 8 张作为固定锚点。
- 验收门限（不满足则整窗结果丢弃）：点数 ≥30、每相机内点 ≥20、重投影 RMS ≤4 px、内点率 ≥0.5、倾斜 ≤25°、相机中心偏离 GPS ≤12σ、航高在范围内。
- 调度：每张图在窗口内会被重解 8 次，所以单次只迭代至多 10 步。

【chain_ground 核心（逐字）】
- 每个“时间上最近、同一航带”的像对贡献一个样本 (B_i, s_i, z_i)，s_i 取内点匹配的质心位移。
- 解 Σ(s_i − B_i/(z_i − h)) = 0。
- 误差约为（航带内俯仰变化幅度）/Σs：10 张约 1%，25 张约 0.4%。
```python
    B, p, z = rows[:, 0], rows[:, 1], rows[:, 2]
    each = z - B / p
    med = np.median(each)
    mad = 1.4826 * np.median(np.abs(each - med))
    keep = np.abs(each - med) <= max(3.0 * mad, 0.15 * np.median(B / p))        # drop broken pairs
    B, p, z = B[keep], p[keep], z[keep]
    lo, hi = float(np.min(z)) - 20000.0, float(np.min(z)) - 1.0
    for _ in range(60):                                                          # monotone in h: bisection
        mid = 0.5 * (lo + hi)
        if np.sum(p - B / (z - mid)) > 0:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi), int(keep.sum())
```

【tools/ba_offline.py 用法】
`python tools\ba_offline.py --session <id> [--calibrate] [--k1 X] [--focal-px F] [--limit N] [--output 文件]`
- 输入：
  - 读取 output/live/<session>/manifest.json：按 capture_time 排序，GPS 中心取 pose_prior.C，初始姿态取 pose.R_wc；
  - 读取 work/<session>/pairs/<id>.npz；
  - 用四舍五入到 1e-9 的归一化坐标作为特征身份，串成 track；
  - 参考帧是时间上的前一张且时间差 ≤20 s 时，chain=True。
- 输出 JSON 字段：seam_published_m、seam_adjusted_m、adjusted_pair_fraction、solves、rms_px、ground、agl_m、mount_tilt_deg、gps_shift_m、solve_ms、targets、可选 calibration、gate。

【realtime/config.py::Config 追加（逐字）】
```python
    ba_enabled: bool = True
    ba_window: int = 8
    ba_max_anchors: int = 8
    ba_min_shared: int = 15
    ba_sigma_px: float = 1.5
    ba_sigma_gps_xy_m: float = 1.0
    ba_sigma_gps_z_m: float = 2.0
    ba_sigma_tilt_deg: float = 5.0
    ba_k1: float = 0.0
    ba_max_rms_px: float = 4.0
    ba_redraw_tol_m: float = 0.5      # re-draw a tile when the adjustment moves its footprint by more than this
    ba_with_attitude: bool = False    # cameras with OPK metadata keep the existing path
    state_compact_interval_s: float = 5.0
```

【osfm_session.py::Session.ba_engine】
```python
def ba_engine(self, focal_px):
    # 惰性创建并缓存；按 camera 键区分
    return window_ba.BaEngine(focal_px, cfg=dict(sigma_px=cfg.ba_sigma_px, sigma_gps_xy=cfg.ba_sigma_gps_xy_m, sigma_gps_z=cfg.ba_sigma_gps_z_m, sigma_tilt_deg=cfg.ba_sigma_tilt_deg, max_rms_px=cfg.ba_max_rms_px, min_agl_m=cfg.min_agl_m, max_agl_m=cfg.max_agl_m), engine=dict(window=cfg.ba_window, max_anchors=cfg.ba_max_anchors, min_shared=cfg.ba_min_shared, k1=cfg.ba_k1))
```
_georeference_pair(self, rel, ref, name, p1, p2, cam1, cam2, inliers, ri, ni)：成功时 rel.i_ref = ri[index]、rel.i_new = ni[index]；选中单应解时 rel.t = geom["t_rel"]。
orient：rel.chain = (ref == candidates[0]) and abs(self.priors[ref].capture_time - self.priors[name].capture_time) <= self.cfg.strip_gap_s

【live_mosaic.py 定向分支：decide_ex(...) 之后、settle_pair(...) 之前（伪代码，逐字）】
```python
ba = None
if cfg.ba_enabled and (prior.src != "opk" or cfg.ba_with_attitude):
    engine = sfm.ba_engine(focal)
    engine.add_frame(name, prior.C, R, sigma_xy=..., sigma_z=...)        # R: decide_ex 给出的姿态，只用它的航向做初值
    pairs = [r for r in rels if r.i_ref is not None and r.b_ref is not None]
    for r in pairs:
        engine.add_pair(r.ref, name, r.i_ref, r.b_ref[:, :2] / r.b_ref[:, 2:3],
                        r.i_new, r.b_new[:, :2] / r.b_new[:, 2:3], chain=r.chain)
    save_tracks(work / "tracks" / (stem + ".npz"), pairs)                # 原子写；供 --resume 重建引擎
    t0 = time.perf_counter()
    ba = engine.solve(ground=sfm.ground.value if sfm.ground.fixed else None)
    record["timing_ms"]["ba"] = (time.perf_counter() - t0) * 1000
    record["ba"] = {k: ba.get(k) for k in ("ok", "reason", "ground", "ground_pairs", "rms_px", "iterations",
                                           "n_points", "n_cameras", "n_free", "gps_shift_m")}   # 只放标量，必须是合法 JSON
if ba and ba["ok"]:
    if not sfm.ground.fixed:
        sfm.ground.set_estimate(ba["ground"], ba["ground_pairs"]); save_session()
    for other, (R_ba, C_ba, g) in ba["changed"].items():
        p = sfm.priors[other]
        corrected[other] = Pose(C_ba, R_ba, p.H, p.Gs, p.capture_time, p.src, p.gps_accuracy_m)
        tiles[other]["pose_status"], tiles[other]["ground"] = "ba_window", g
        if other != name and footprint_shift_m(tiles[other], corrected[other], g) > cfg.ba_redraw_tol_m and other not in redraw:
            redraw.append(other)
    status, C, R = "ba_window", corrected[name].C, corrected[name].R
    used = 时间最近且带方位向量的那个 rel（供 seam_pair / pairs/*.npz 沿用现有接缝诊断）
    # 不调用 settle_pair：不再用单像对结果改参考帧姿态，也不再把单像对"闭合地面"喂给 GroundModel
else:
    现有流程不变（settle_pair 等），该帧按 decide_ex 的状态发布；record["msg"] 追加平差被拒的原因
```

【footprint_shift_m】
footprint_shift_m(tile, pose, ground) = ‖ΔC_xy‖ + 航高 × 旋转角(弧度) + 0.5×|Δ地面|，相对 tile["drawn"] 与 tile["ground_used"] 计算。

【state.py 要点】
- State(session, directory, resume=False, compact_interval_s=5.0)
- publish() → 校验 + 内存更新（不变）→ _append(record, source)：一行 JSON + flush + fsync，失败则回滚内存 → 距上次 ≥ compact_interval_s 时 compact()
- compact()：用原 _save() 重写 manifest.json（临时文件 + fsync + os.replace，保留 0.5 s PermissionError 重试），然后删除日志
- close()：有未压缩内容则 compact
- resume=True：读 manifest.json → _replay_journal() 回放 seq 更大的行，遇到残缺的最后一行即停止
- 新会话若已有 manifest 或日志 → FileExistsError
- load_manifest(directory)：只读，供 validate_geometry / report / replay 使用
~~~

## 核实结果

**1. OpenSfM 源码事实**

- **ODM 对应的 OpenSfM 版本：** ODM master 的 `SuperBuild/cmake/External-OpenSfM.cmake` 写的是 `GIT_REPOSITORY https://github.com/OpenDroneMap/OpenSfM/`、`GIT_TAG 118771173cdf2ece8869f8b4e363d56a3d0b0c5c`，与你核对用的提交一致。但我没能读到 v3.6.2 标签（2026-08-12 发布，ODM 提交 47f41f1f…）下的这个文件；另有搜索结果显示该文件旧版本曾钉 `c5328439…`。所以“3.6.2 = 118771173”**只是很可能，未确认**，以本机为准。

- orientation_prior / up-vector：

   上游 main 的 

  ```
  ba_helpers.cc
  ```

   确有 

  ```
  constexpr double std_dev = 1e-3; ba.AddAbsoluteUpVector(...)
  ```

  ，

  ```
  vertical
  ```

   时 up 向量为 

  ```
  (0,0,-1)
  ```

  。

  - 注意 1：main 的写法是 `if (up_vector) {...}`，你引用的是 `if (do_add_align_vector)` / `shot->id_`，属于版本差异，语义相同。
  - 注意 2（与你的陈述相比需补充）：main 中**只有全局 `BAHelpers::Bundle`** 加这个先验，`BundleLocal`、`BundleShotPoses` 不加。这一点没有在 ODM fork 上核实。

- **DetectAlignmentConstraints：** 点数 <3 返回 `orientation_prior`。共线判断用中心化点散布矩阵的特征值：超过一个特征值 <1e-10，或最大/中间特征值之比 >5e3，就判为线，返回 `orientation_prior`；否则返回 `naive`。与你的陈述一致，并补充了具体阈值。

- **reconstruct_from_prior：** 搜索片段显示它复制先验的 cameras/shots，对先验影像做三角化，然后 `paint_reconstruction`，片段中没有 `bundle(`。“不调用 bundle”与你一致，但函数全文没拿到，只算**部分核实**。片段里出现的是 `triangulate_shot_features`，而不是你写的 `retriangulate`，这是**措辞上的小出入**，以本机源码为准。

- **pybundle 接口：** `bundle_adjuster.h` 中有 `AddPointProjectionObservation`、`AddRigInstancePositionPrior`、`AddAbsoluteUpVector`、`AddAbsolutePan/Tilt/Roll`、`AddPointPrior(id, position, std_deviation, has_altitude_prior)` 等。**与你的陈述不一致的地方：** 它有按点的位置/高程先验，可以近似表达“点在某高度上”，只是没有“共享未知平面”这类约束。我已把 Prompt 里“表达不了”改成“可近似，但外部管理成本高、无法离线单测”。

- 上游 Python `config.py` 默认 `align_method: "auto"`、`align_orientation_prior: "horizontal"`。

**2. 文献支撑**

- **平面场景的相对定向：** 平面场景下单应分解一般有两组物理上可行的解（Malis & Vargas 等，“Deeper understanding of the homography decomposition”）。Planar-SfM（Pragier 等，arXiv:2606.31979，ICPR 2026 录用）指出，单一主平面场景下用对极几何估计位姿“is subject to a two-parameter ambiguity, resulting in a multifold solution space”。这些支持 R1 的方向。但“1° 俯仰 ≈ 5% 航高”“0.4 px/度”是你自己的推导，我**没有找到直接给出该数值的文献**。
- **Doming：** James & Robson (2014, ESPL 39:1413–1420, DOI 10.1002/esp.3609) 指出，系统性 doming 来自“near‐parallel imaging directions and inaccurate correction of radial lens distortion”，误差大小与径向畸变误差成线性关系；摘要还指出自检校“inherently leads to erroneous radial distortion estimates and associated DEM error”，加倾斜影像并采用其建议的航线，在没有控制点时“can reduce DEM error by up to two orders of magnitude”。这支持“k1 不在线估计、需要多航向离线标定”。“k1 等效相对俯仰约 0.67·k1”是你的推导，文献没有直接给出。Fraser (1997, ISPRS J. Photogramm. Remote Sens. 52(4):149–159) 写道“In the author's experience, radial lens distortion is the most stable of all calibration [parameters]”，支持离线标定一次、实时固定使用。
- **带表面/高程约束的平差：** NASA Ames Stereo Pipeline 的 `bundle_adjust --heights-from-dem` 把三角化点约束到已知 DEM，强度由 `--heights-from-dem-uncertainty`（DEM 的 1σ 不确定度，单位 m，“A smaller value constrains more the triangulated points to the DEM”）控制，并配合 `--heights-from-dem-robust-threshold`（默认 0.1）做鲁棒处理，作用类似本方案的 Huber 地面项；卫星影像领域也把 DEM 作为平差中的伪观测。这类方法常叫“DEM/高程约束光束法平差”或“hybrid bundle adjustment”（如 ISPRS 2017 把连接点约束到建筑模型平面）。你的“平面约束”是它的特例：用常数平面代替 DEM，用航带视差代替外部 DEM。这一点有依据。

**3. 滑动窗口平差的常规做法：** Demmel 等 (ICCV 2021) 和 Scaramuzza 的课程讲义都把滑动窗口 BA 描述为固定滞后平滑，用 Schur 补消去路标点，并对窗口外状态做边缘化或固定；DM-VIO（von Stumberg & Cremers, IEEE RA-L 2022）在光束平差中“keep a maximum of N_f=8 keyframes”。你的方案用固定锚点代替边缘化先验，更简单，但会丢掉锚点的不确定性信息，这一点我认为可以接受。GPS 先验 σ 取 1.0/2.0 m，我**没有找到权威的取值依据**；它代表“质量未知的非 RTK GPS”，属于工程选择。

**4. Windows 上的日志可靠性**

- Python 文档：`os.fsync` 在 Windows 上调用 MS `_commit()`，要先 `f.flush()`。python-atomicwrites 文档说明 Windows 上不保证磁盘内部缓存已落盘。
- 多个开源项目记录过：Defender、索引器或并发读者持有句柄时，`os.replace` 会报 PermissionError（WinError 5/32），通行做法是有界退避重试（约 0.5–1 s）并清理临时文件。这和项目里“至多 0.5 s 重试”一致。
- 残行处理的通行原则：残缺记录只可能是最后一条，而且从未被确认，丢弃即可；更稳妥的做法是每行带校验和（CRC）。参考实现用“JSON 解析失败即停止”，等价于不带 CRC 的版本。我在风险里建议考虑加 CRC。

**5. k1 量级**

- S6100X 官方规格是 61 MP、9552×6368、40 mm（可选 56 mm）、F5.6、全画幅，传感器宽度在不同经销商处写作 34/35.7/36 mm。2388×1592 正好是原图的 1/4。f≈2653.3 px 对应 36 mm 宽（40×2388/36）；如果按 35.7 mm 算约 2676 px，相差约 0.8%，会让航高/尺度出现同量级的系统偏差。
- **我没有查到这台相机或 40 mm 航测定焦的 k1 公开值。** 作为对照，ODM 社区公开的 DJI FC3411（广角，焦距约 0.64）k1≈−0.077～−0.083。长焦定焦的畸变通常更小，所以 |k1|≈0.01–0.05 的假设合理但**未证实**，要靠阶段 0 的 `--calibrate` 得到。

**6. 给 Codex 写提示的建议：** OpenAI 的 Codex 最佳实践建议：持久规则放在 AGENTS.md；任务里写清目标、上下文、约束和“完成标准（必须通过的命令）”；多步骤任务先做计划；要求 Codex 写测试、跑检查并自查。本 Prompt 按这些建议组织为：先读 AGENTS.md 并列计划、分阶段提交、每阶段给自检命令、阶段 0 设失败即停的闸门、验收阈值不得放松。

## 待确认 / 风险

- **ODM 3.6.2 钉的 OpenSfM 提交未直接确认**，`reconstruct_from_prior` 全文也没读到。不影响方案，因为方案不依赖 OpenSfM 的 BA，但 API_NOTES.md 要以本机为准。
- **焦距像素值**依赖传感器宽度（34/35.7/36 mm 说法不一），可能带来约 1% 的尺度/航高系统偏差。建议用阶段 0 的 `agl_m` 与已知地面高程交叉检查。
- **日志无 CRC**：断电时如果最后一行恰好是合法但被截断的 JSON（概率很低），会被当成有效记录。可以考虑以后给每行加校验和。
- **未验证项**：真实同名点效果、接线、坡度 >1% 的测区。
- **GPS σ 与门限是工程取值**，没有外部依据；真实数据上 `gps_shift_m` 分布要回报。

## 需要你确认或提供

1. 相机安装方式：3D 打印支架固定还是云台？是否朝后安装？大致安装倾角多少？
2. GPS 类型：普通单点、RTK 还是 PPK？
3. 是否愿意提供 `work\scale_fix674_20261113\pairs\` 和 `output\live\scale_fix674_20261113\manifest.json`，让我在真实数据上复核阶段 0？
4. 测区是否基本平坦（坡度 <1%，没有大面积高差）？基本平坦