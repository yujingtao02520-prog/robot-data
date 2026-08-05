# 数据质量评估方法（可解释性指南）

> 本文档定义「如何评估 RGB-D 解析产物的质量」，核心诉求是**可解释性**：每一个评估结论都必须能被拆解到「具体指标 → 计算方式 → 阈值依据 → 原始测量值」，让看报告的人不仅知道「好不好」，还能知道「为什么这么判、不正常时根因在哪」。
>
> 项目概况见 `project-overview.md`；战略背景见 `robot-data-pipeline-plan.md`。

---

## 0. 为什么需要「可解释」的评估

一个笼统的「成功率 99%」无法回答这些关键问题：

- 那些被「匹配」的帧，时间上真的对齐了吗，还是误差已经接近一个帧周期？
- Depth 值是真实的毫米数，还是被伪彩编码后无法还原？
- 6 个切片能拼成连续时间轴吗，边界有没有重复或缺口？
- 标定不完整时，下游做空间对齐会不会得到错误结果？

因此本指南遵循五条原则：

1. **可追溯**：每个结论指向原始字段（`manifest.json` / `rgb_depth_matches.csv` / `depth/*.npz`）；
2. **阈值有依据**：阈值来自物理常量（如帧周期）或经验，并写明理由，而非拍脑袋；
3. **结论可分解**：总评 → 维度 → 指标 → 原始值，任何一级都能展开，不存在黑盒打分；
4. **异常带根因指向**：每个指标异常时给出「最可能的原因」和「下一步该查什么」；
5. **区分技术无效与内容无效**：技术坏帧可高置信自动拒绝；内容好坏需要人或更高级模型判断，不能混为一谈。

## 1. 评估维度总览

| 层级 | 维度 | 回答的问题 | 主要数据源 |
| --- | --- | --- | --- |
| L1 | 技术有效性 | 解析过程成功了吗？产物齐全吗？ | `manifest.json` |
| L2 | 时间戳完整性 | 时间轴可信吗？丢帧了吗？ | CSV 时间戳列 |
| L3 | RGB-Depth 时间对齐 | 配对的 RGB 和 Depth 是同一时刻吗？ | CSV `delta_us`、`match_status` |
| L4 | Depth 数值质量 | Depth 值是真实毫米吗？有效率够吗？ | `depth/*.npz`、`depth_scale_mm` |
| L5 | 标定完整性 | 能做 Depth→RGB 空间投影吗？ | `manifest.calibration` |
| L6 | 跨切片连续性 | 多个 bag 能拼成连续 session 吗？ | 多个 bag 的 CSV/manifest |
| L7 | 元数据完整性 | 知道这批数据来自哪个店/工位/日期吗？ | `manifest.batch_info` |

下面每个维度按统一模板展开。**当前实测基线**列用的是项目自带 6 个 bag 的真实测量结果，可作为后续新数据的对照参照。

---

## 2. L1 技术有效性

- **定义**：解析流程是否正常完成、产物文件是否齐全、帧数是否在合理区间。
- **为什么重要**：这是「数据能不能用」的硬门槛。失败的解析会留下空目录或半成品，下游若不检查会静默拿到错误数据。
- **怎么算**：
  - 读 `manifest.status`，区分 `succeeded` / `failed` / `cancelled`；
  - 检查 `outputs` 中声明的文件是否真实存在（`rgb.mp4`、`depth_preview.mp4`、`depth/` 目录、CSV）；
  - 检查 `matched_frames` 是否 > 0，并与 `duration_ms` 推算的期望帧数比较。
- **指标与阈值**：

  | 指标 | 阈值 | 依据 |
  | --- | --- | --- |
  | `status` | 必须 `succeeded` | 失败 bag 必须拒收 |
  | 声明产物存在性 | 全部存在 | 缺任一即 `needs_review` |
  | `matched_frames` | > 0 且 ≈ `duration_ms/1000 × 期望FPS` | 偏离 > 20% 需解释 |

- **如何解读**：
  - `failed` → 查 `manifest.error`、bag 是否损坏、SDK 回放是否报错；
  - 产物缺失 → 多为解析中途崩溃或被取消，需重跑；
  - 帧数远低于期望 → 通常是大量 `rejected_framesets`（见 L2 丢帧）。
- **当前实测基线**：5/6 `succeeded`，`camera_1_rgb_depth_006` `failed`（需排查补跑）。成功的 5 个 bag 产物齐全。

## 3. L2 时间戳完整性

- **定义**：设备时间戳是否单调、采样是否均匀、有没有丢帧或时间间隙。
- **为什么重要**：时间戳是一等数据（PLAN §3.3）。若时间戳回跳或不均匀，固定 FPS 视频会掩盖真实丢帧，下游同步、插值、Episode 切分全部会错。
- **怎么算**（基于 CSV 的 `rgb_timestamp_us`，按 `frame_index` 排序）：
  ```python
  ts = np.array([r["rgb_timestamp_us"] for r in rows], dtype=np.int64)
  diffs = np.diff(ts)                       # 相邻帧间隔 (µs)
  mono = np.all(diffs >= 0)                 # 单调非降
  median_gap = np.median(diffs)
  actual_fps = 1e6 / median_gap             # 实际采样率
  dropped = np.sum(diffs > 1.5 * median_gap)  # 间隙超过 1.5 倍中位间隔
  ```
- **指标与阈值**：

  | 指标 | 阈值 | 依据 |
  | --- | --- | --- |
  | 单调性 | `diffs >= 0` 全成立 | 时钟回跳即数据不可信 |
  | 名义 vs 实际 FPS | 偏差 < 10% | 偏差大说明真实采样率与设定不符 |
  | 丢帧比例 (`dropped/total`) | < 1% (warn) / < 5% (reject) | PLAN §7 `max_dropped_frame_ratio: 0.01` |
  | 间隔分布 | P99 间隙 / 中位间隙 < 2 | 锯齿状间隙暗示周期性丢帧 |

- **如何解读**：
  - 不单调 → 设备时钟问题或切片拼接错位，必须查 SDK 时间戳接口；
  - 实际 FPS 显著低于名义（如本例 24 vs 30）→ **不是 bug，但必须记录**，所有依赖「30 FPS」的下游假设都要修正；可能原因：采集端设定非 30、USB 带宽限制、主机负载；
  - 周期性大间隙 → 通常对应特定传感器负载（如同时开 IR）或主机调度。
- **当前实测基线**（bag 002）：`rgb_timestamp_us` **严格单调递增** ✓；实际约 **23.86 FPS**（名义 30，偏差 ~20%），需在下游显式采用实际采样率。

## 4. L3 RGB-Depth 时间对齐

- **定义**：每一对配对的 RGB 与 Depth 是否真的来自同一时刻。
- **为什么重要**：这是 RGB-D 数据的根本。时间错配会让 Depth 贴到错误的 RGB 像素上，几何对齐、点云、模仿学习全错。
- **怎么算**（基于 CSV `delta_us`）：
  ```python
  abs_delta = np.abs(np.array([r["delta_us"] for r in rows]))
  median, p95, p99, mx = np.percentile(abs_delta,[50,95,99,100])
  matched_ratio = np.mean(np.array([r["match_status"]=="matched" for r in rows]))
  ```
  并画出 `delta_us` 时间序列，检查固定偏移、周期锯齿、长期漂移、bag 边界跳变。
- **指标与阈值**：

  | 指标 | warn | reject | 依据 |
  | --- | --- | --- | --- |
  | median \|delta\| | < 20 ms | < 50 ms | 30 FPS 帧周期 33.3 ms；PLAN §11.3 |
  | P95 \|delta\| | < 20 ms | < 50 ms | 尾部才是风险所在 |
  | matched 覆盖率 | > 99% | > 95% | 错配应极少 |
  | 漂移 (序列首尾 median 差) | < 5 ms | < 10 ms | 稳定系统不应漂移 |

  > **关键阈值依据**：一个 30 FPS 帧周期 ≈ 33.3 ms。对齐误差必须**远小于**一个帧周期，否则可能把相邻帧错配。`warn=20ms`（约 0.6 帧周期）已偏紧，`reject=50ms`（约 1.5 帧周期）基本可判定为错配。

- **如何解读**：
  - median 稳定在 ~1 ms（如本例）→ SDK 聚合配对质量高，可放心用；
  - 存在稳定固定偏移（如恒为 +5 ms）→ 可用 median 做候选修正后重匹配（PLAN §11.3）；
  - 锯齿状 → 多为两路传感器采样相位差，通常可接受但要记录；
  - 长期漂移 → 时钟域不一致，需做离线相关性校正；
  - bag 边界突变 → 切片拼接问题（关联 L6）。
- **当前实测基线**（bag 002）：median **1034 µs**、max **1054 µs**、**matched 100%**——远优于阈值，对齐质量极高。注意存在一个稳定的 ~1 ms 系统偏移，可在后续做候选修正。

## 5. L4 Depth 数值质量

- **定义**：Depth 是真实的毫米值吗？有效率够吗？有没有全零/空洞/跳变？
- **为什么重要**：Depth 被伪彩编码成 MP4 就丢失了数值（PLAN §2 第 3 点风险）。只有 raw `uint16` + 正确的 `depth_scale` 才能用于几何计算。
- **怎么算**（加载 `depth/*.npz` 的 `depth_raw`）：
  ```python
  data = np.load("depth/depth_00000.npz")
  raw = data["depth_raw"]            # [N,H,W] uint16
  scale = float(csv_row["depth_scale_mm"])   # 逐帧
  depth_mm = raw.astype(np.float32) * scale
  valid = (depth_mm >= min_depth) & (depth_mm <= max_depth)
  valid_ratio = valid.mean(axis=(1,2))       # 逐帧有效率
  zero_frames = np.mean(raw.sum(axis=(1,2))==0)
  ```
- **指标与阈值**：

  | 指标 | 阈值 | 依据 |
  | --- | --- | --- |
  | `depth_scale_mm` 一致性 | 全帧相同或波动 < 1% | scale 跳变会让深度突变 |
  | `dtype` | `uint16` | 非 uint16 说明数据被污染 |
  | 逐帧有效率 | > 30% | PLAN §7 `min_depth_valid_ratio: 0.30` |
  | 全零帧比例 | < 1% | 全零 = Depth 传感器失效 |
  | shape | 与 `manifest.depth_size` 一致 | 不一致说明解码错位 |

- **如何解读**：
  - scale 跳变 → 设备模式切换或 SDK 异常；
  - 有效率低 → 多为相机距离超范围、强反光或镜头遮挡；
  - 全零帧 → 相机掉线，整段应 `reject`（reason `DEPTH_INVALID`）。
- **当前实测基线**：`depth_scale_mm = 1.0`（全帧一致），`uint16`，shape 640×576 与 manifest 一致 ✓。（逐帧有效率/全零帧尚未批量统计——见 §8 自动化建议。）

## 6. L5 标定完整性

- **定义**：是否有完整的内参与 Depth→Color 外参，能否做 Depth→RGB 空间投影。
- **为什么重要**：没有完整外参，Depth 无法可靠贴到 RGB 像素上，aligned Depth 与点云都不可信。
- **怎么算**：读 `manifest.calibration`：

  | 字段 | 要求 |
  | --- | --- |
  | `status` | `complete` 才能做几何；`incomplete` 只能生成 debug preview |
  | RGB 内参 `camera_matrix` | 存在 |
  | Depth 内参 `camera_matrix` | 存在 |
  | Depth→Color 旋转 | 长度 9（3×3 行优先）或 3（旋转向量） |
  | Depth→Color 平移 | 长度 3 |

- **如何解读**：
  - `complete` → 可输出正式 aligned Depth 与点云；
  - `incomplete`（旋转缺失）→ **禁止**把结果标记为正式 aligned Depth；只能做 `calibration_incomplete` 状态的 debug 预览；需从 bag/SDK 重新读取完整外参。
- **当前实测基线**：全部 5 个成功 bag 均为 **`incomplete`**——`depth_to_color_extrinsic.translation_mm` 有值但旋转矩阵为空。**当前数据无法做可靠的 Depth→RGB 空间对齐**，这是 P0 级阻塞项。

## 7. L6 跨切片连续性

- **定义**：多个 bag 切片能否拼成一个连续 session？边界有没有重复帧、缺口或时间戳回跳？
- **为什么重要**：一个采集 session 常被切成多个 bag（本例 6 个，各约 121 s）。切片只是存储边界，不是语义边界（PLAN §3.5）。拼接错会导致跨切片的 Episode 被错误拆分或重复。
- **怎么算**（跨 bag）：
  - 按相机/segment index 排序；
  - 比较相邻切片的末尾时间戳与下一切片的首时间戳：连续？重置？回退？缺口？
  - 检测边界重复帧（相同 device timestamp）与缺失帧；
  - 记录 `raw_timestamp_ns` 与修正后的 `session_timestamp_ns`、`correction_reason`。
- **指标与阈值**：

  | 指标 | 阈值 |
  | --- | --- |
  | 相邻切片时间戳衔接 | 连续或可解释的偏移 |
  | 边界重复帧 | 0（或仅在逻辑索引去重） |
  | 边界缺口 | 必须保留真实 gap，禁止伪造帧填补 |

- **如何解读**：
  - 末尾时间戳 ≈ 下一切片首时间戳 → 连续，直接拼；
  - 下一切片时间戳从更小值重新开始 → 每段重置，需计算 segment offset；
  - 边界时间间隙 → 保留真实 gap 并记录，不能伪造图像填补。
- **当前实测基线**：**尚未实现跨切片时间轴拼接**（当前每个 bag 独立解析）。这是 Phase 2 的工作，本维度目前无法评估，标记为「能力缺口」。

## 8. L7 元数据完整性

- **定义**：每条数据能否追溯到店铺、工位、日期、硬盘、操作人。
- **为什么重要**：来源不清的数据无法用于训练集划分，会导致 train/validation 泄漏、无法定位问题批次。
- **怎么算**：统计有 `batch_info` 的 bag 占比，以及 `metadata_tags` 各字段填充率。
- **阈值**：100% 的成功 bag 应有 `batch_info`，且 `store_name` / `collection_date` 非空。
- **当前实测基线**：5/5 成功 bag 均有 `batch_info`（`茶白道_2026-07-10`）✓；失败 bag 无（符合预期）。

---

## 9. 健康度评分卡（可分解的总评）

总评**不是一个黑盒分数**，而是下表的逐维度判定汇总。每个维度独立给出 `pass` / `warn` / `fail`，整体取**最差的维度**作为数据集状态（木桶原则），对应 PLAN §7 的四档：

```
accepted | accepted_with_warnings | needs_review | rejected
```

| 维度 | 当前判定 | 关键证据 |
| --- | --- | --- |
| L1 技术有效性 | ⚠️ warn | 5/6 成功，006 失败需补跑 |
| L2 时间戳完整性 | ✅ pass | 单调递增；⚠️ 但实际 24 FPS vs 名义 30，下游须修正 |
| L3 RGB-Depth 对齐 | ✅ pass | delta median 1034 µs，matched 100% |
| L4 Depth 数值 | ✅ pass（待补统计） | scale 1.0、uint16、shape 一致；有效率/全零帧待批量统计 |
| L5 标定 | ❌ fail | incomplete（旋转缺失），无法做空间对齐 |
| L6 跨切片连续性 | ❌ n/a | 未实现拼接 |
| L7 元数据 | ✅ pass | 成功 bag 均含 batch_info |

**当前数据总评：`needs_review`**——时间对齐与数值质量都很好，但**标定不完整**（无法做几何）且**一个 bag 解析失败**，不能直接进入几何处理阶段。优先修复 L5（补外参）与 L1（补跑 006），再补 L4 的批量统计，即可升至 `accepted_with_warnings`。

## 10. 自动化建议（把评估变成 Gate）

为避免人工逐项核对，建议把上述检查落成自动 Gate（对应 PLAN §11.10 的阶段门）：

1. **Gate-解析后**：自动跑 L1（status/产物/帧数）、L3（delta 统计）、L5（标定状态）、L7（batch_info 覆盖）——全部基于已有 manifest/CSV，零成本；
2. **Gate-Depth 抽检**：对每个 bag 随机抽 N 帧 npz，跑 L4（有效率/全零/shape）；
3. **Gate-跨切片**：实现 L6 时间轴拼接后，自动输出边界报告；
4. **报告**：每个 session 生成 `qa_report.json` + HTML，包含所有维度的指标值、阈值、判定与根因指向。

实现位置建议：在 `program/data_analysis/` 下新增 `qa.py`，输出结构化结果供 GUI 与 CLI 共用，保持「GUI/CLI 调用同一套业务接口」的约束。

---

## 附：评估检查清单（拿到一批解析产物后照此执行）

- [ ] 每个 bag 的 `manifest.status == succeeded`？失败的有 `error` 记录？
- [ ] `outputs` 声明的文件都真实存在？
- [ ] CSV 时间戳单调？实际 FPS 是多少，与名义差多少？
- [ ] `delta_us` 的 median/P95/max 多少？matched 覆盖率？序列有没有漂移？
- [ ] `depth_scale_mm` 一致吗？抽几帧 npz 看有效率与全零帧？
- [ ] `calibration.status` 是 complete 吗？旋转和平移都齐吗？
- [ ] 多个 bag 的时间戳能衔接吗？边界有重复或缺口吗？
- [ ] 每个成功 bag 都有 `batch_info` 吗？关键字段非空吗？
- [ ] 以上每一项，结论能拆解到原始字段和阈值依据吗？（可解释性自检）
