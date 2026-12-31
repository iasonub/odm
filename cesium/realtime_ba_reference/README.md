# 光束平差参考实现

配套的 Codex Prompt 另行提供。这个目录这次是**必需的**：`window_ba.py` 有 560 多行数值代码，Prompt 里只放要点，
Codex 要从这里原样复制。解压到 `D:\opendronemap\cesium\realtime_ba_reference\`（与 `realtime\`、`output\`、`tools\` 平级）。

## 内容

| 文件 | 性质 | 说明 |
|---|---|---|
| `realtime/window_ba.py` | 新增，原样复制 | 平面约束的滑动窗口光束平差：`solve_window`、`TrackStore`、`similarity_shift`、`chain_ground`、`BaEngine`；只依赖 numpy |
| `realtime/state.py` | 修改后的整文件 | 每次发布只追加一行日志，manifest.json 每 5 秒和退出时重写；`STATE.diff` 是相对你这次上传版本的差异 |
| `tools/ba_offline.py` | 新增，原样复制 | 不需要 OpenSfM、不需要影像：用已完成会话的 `manifest.json` 和 `pairs/*.npz` 跑一遍平差，输出平差前后的接缝统计 |
| `realtime/tests/synthetic_ba.py` | 新增 | 更苛刻的合成航线：逐帧姿态变化、倾斜安装、未建模镜头畸变、匹配点成簇、地物起伏、GPS 噪声 |
| `realtime/tests/test_window_ba.py` | 新增，11 项 | 求解器、连接点、地面高度、滑动窗口、漏帧、畸变标定 |
| `realtime/tests/test_state_journal.py` | 新增，5 项 | 日志持久化、恢复、断电残行、耗时不随会话增长 |
| `realtime/tests/test_ba_offline.py` | 新增，1 项 | 离线工具在合成会话上的端到端检查 |

`realtime/__init__.py`、`realtime/tests/__init__.py` 是空文件，只为能在本目录单独跑测试，不要拷进工程。

## 自检

在本目录下（只需要 numpy）：

```
python -m unittest discover -s realtime/tests -t .
```

应输出 `Ran 17 tests ... OK`（约 1 分钟）。

## 第一步先做这个（十分钟，不改任何代码）

把 `realtime/window_ba.py` 和 `tools/ba_offline.py` 拷进工程后，对上次的 674 张会话运行：

```
python tools\ba_offline.py --session scale_fix674_20261113 --calibrate --output docs\ba_offline_674.json
```

它用上次真实匹配出来的同名点，直接告诉你平差后的接缝是多少。合成数据上是从 3 米以上降到 0.3 米左右；
真实数据上是多少，要看这一步的输出。**如果这一步不达标，先不要往下接实时流程，把输出的 JSON 发回来。**

## 已验证与未验证

已验证（合成数据）：求解器与通用最小二乘解一致；镜头未标定、相机倾斜安装、相机朝后安装、GPS 误差 1.5 米、
25% 地物起伏、5% 错误匹配、每 5 帧漏 1 帧、80 张 5 条航带，接缝中位数都在 0.1–0.35 米。

未验证：真实数据（没有拿到真实同名点）；与 `osfm_session.py`、`live_mosaic.py` 的接线（由 Codex 按 Prompt 完成）。
