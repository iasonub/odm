# realtime 贴图错位修复 · 参考实现（2026-11-13）

这是给 Codex 对照用的"标准答案"，不是直接覆盖的安装包。配套的 Codex Prompt 另行提供。

## 放在哪里

解压到 `D:\opendronemap\cesium\realtime_fix_reference\`（与 `realtime\`、`output\` 平级）。
不要直接覆盖 `realtime\` 下的同名文件，由 Codex 按 Prompt 合并。

## 内容

| 文件 | 性质 | 说明 |
|---|---|---|
| `realtime/pair_geometry.py` | 新增 | 一对影像的相对定向 + 两个 GPS 点 → 尺度、航高、地面高程、绝对姿态；只依赖 numpy + cv2 |
| `realtime/ground_model.py` | 新增 | 地面高程模型：来源优先级、滑动中位数、何时需要重贴 |
| `realtime/pose.py` | 修改后的整文件 | `select_candidates`、`decide_ex`、`settle_pair` 等 |
| `realtime/config.py` | 修改后的整文件 | 新增配置项，`min_overlap` 含义改为面积重叠率 |
| `realtime/osfm_session.py` | 修改后的整文件 | 去掉"GPS 高度减 30 米"，新增 `_georeference_pair` 等 |
| `realtime/live_mosaic.py` | 修改后的整文件 | worker 循环：等尺度、重贴、rev 递增、积压降级 |
| `PATCH.diff` | 差异 | 上面四个修改文件相对你 11 月 13 日上传版本的 unified diff |
| `realtime/tests/synthetic.py` | 新增 | 合成航线（无姿态、无相对高度、相机固定倾斜、航向重叠 44%） |
| `realtime/tests/test_pair_geometry.py` | 新增 | 6 项：尺度/航向/倾斜、GPS 噪声、平面二义性、退化像对、反向航带、二维相似回退 |
| `realtime/tests/test_flow.py` | 新增 | 3 项：决策流程 |
| `realtime/tests/test_worker_flow.py` | 新增 | 9 项：用桩模块把 `live_mosaic.run()` 的 worker 循环端到端跑一遍 |

`realtime/__init__.py`、`realtime/tests/__init__.py` 是空文件，只为了能在本目录里单独跑测试，不要拷进工程。

## 自检

在本目录下执行（只需要 numpy 和 opencv-python，不需要 OpenSfM，不需要影像）：

```
python -m unittest discover -s realtime/tests -t .
```

应输出 `Ran 18 tests ... OK`。

## 已验证与未验证

已验证（合成数据）：几何公式与符号约定、决策流程、worker 循环（等尺度、首对影像后补贴、重贴、恢复 session、积压降级、相机朝后/朝侧安装）。

未验证，需要 Codex 在本机核对：

- 真实 OpenSfM 调用路径（特征、匹配、`two_view_reconstruction_general` 的返回值）。
- 我没有看到的文件：`footprint.py`、`state.py`、`report.py`、`watcher.py`、`server.py`、`output/viewer.html`、`tools/replay.py`、现有测试。
- 真实影像上的接缝误差，需要用 `D:\yancheng_compressed\wz_flight2` 新建 session 实测。
