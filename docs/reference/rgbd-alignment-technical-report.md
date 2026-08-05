# RGB-D 数据提取、标定、对齐与质量评估技术说明

| 文档属性 | 内容 |
|---|---|
| 文档编号 | RGBD-ALIGN-TR-001 |
| 版本 | 1.0 |
| 状态 | 技术评审版 |
| 更新日期 | 2026-07-15 |
| 适用项目 | Orbbec RGB-D Bag 数据解析与质量检查 |
| 适用设备 | Orbbec Femto Bolt，序列号 `CL8L56301E4` |
| 主要实现 | [`program/extractor.py`](../../program/extractor.py) |
| 外参验证 | [`alignment_checks/verify_bag_extrinsics.py`](../../alignment_checks/verify_bag_extrinsics.py) |

---

## 摘要

本文说明本项目如何从 Orbbec `.bag` 文件中提取 RGB、原始深度、相机内参、畸变参数以及 Depth-to-Color 外参，并解释如何使用 Orbbec SDK `AlignFilter(COLOR_STREAM)` 将深度映射到 RGB 像素坐标系。文档同时给出时间同步、外参健康度、空间重投影、深度有效率和帧提取完整性的评估公式。

针对“湖嗦_出餐工位/2026-07-10”共 10 段实际输出，主要结论如下：

1. **已保留帧对的时间同步质量良好。** 共分析 16,054 对 RGB-D 帧，时间戳绝对差中位数为 1.075 ms，P95 为 1.083 ms，最大值为 1.097 ms，超过 50 ms 阈值的帧数为 0。
2. **内参与外参已经在提取阶段写入输出。** `camera_intrinsics.json` 包含 RGB/Depth 内参、畸变参数、Depth-to-Color 旋转矩阵和平移向量，数据来源为 Bag 回放上下文中的 `Pipeline.get_camera_param()`。
3. **空间对齐采用 SDK，而不是简单缩放。** `AlignFilter` 执行深度反投影、坐标系变换、RGB 重投影、畸变处理、遮挡竞争和无效区域处理，输出目标尺寸为 RGB 的 1920×1080。
4. **帧提取完整性存在明显问题。** 按首末 RGB 帧号跨度计算，10 段数据仅保留约 44.05% 的帧，对应有效采样率约 13.262 FPS；输出视频仍按 30 FPS 编码，因此播放时间会被压缩约 2.26 倍。
5. **当前只能确认定性空间对齐，不能宣称具体像素精度。** 目前已有 SDK 对齐结果和 overlay 视觉检查，但尚未使用棋盘格或 AprilTag 计算重投影 RMSE。
6. **导出的原始旋转矩阵需要进一步复核。** 其行列式为 0.994409，正交误差为 0.011152，不是严格的 $SO(3)$ 旋转矩阵。SDK 内部对齐仍使用自身标定链；如果要在 SDK 外手工重投影，应先确认矩阵布局和字段语义。

---

## 1. 文档范围与术语

### 1.1 本文覆盖的处理链

本文覆盖以下完整链路：

```mermaid
flowchart LR
    BAG["Orbbec .bag"] --> PLAYBACK["PlaybackDevice + Pipeline"]
    PLAYBACK --> FRAMESET["RGB-D FrameSet"]
    FRAMESET --> RGB["RGB 解码"]
    FRAMESET --> RAWD["原始 uint16 Depth"]
    FRAMESET --> CALIB["内参、畸变、外参"]
    FRAMESET --> ALIGN["AlignFilter 到 Color 空间"]
    RGB --> RGBMP4["rgb.mp4"]
    RAWD --> NPZ["depth/depth_*.npz"]
    RAWD --> DPREVIEW["depth_preview.mp4"]
    ALIGN --> OVERLAY["rgb_depth_overlay.mp4"]
    FRAMESET --> CSV["rgb_depth_matches.csv"]
    CALIB --> CALIBJSON["camera_intrinsics.json"]
    CSV --> MANIFEST["manifest.json"]
    CALIBJSON --> MANIFEST
    OVERLAY --> MANIFEST
```

### 1.2 关键术语

| 术语 | 定义 |
|---|---|
| 时间同步 | RGB 帧和 Depth 帧在采集时间上的对应程度 |
| 空间对齐 | 将 Depth 像素及其三维点映射到 RGB 像素坐标系 |
| 内参 | 单个相机的焦距、主点等成像参数 |
| 畸变参数 | 描述镜头径向和切向畸变的参数 |
| 外参 | Depth 坐标系到 Color 坐标系之间的旋转和平移 |
| Raw Depth | 未对齐、未伪彩化的原始 `uint16` 深度矩阵 |
| Aligned Depth | 通过标定参数映射到 RGB 像素坐标系的深度图 |
| Overlay | RGB 与对齐深度伪彩结果的半透明叠加，仅用于观察 |
| FrameSet | SDK 同时返回的一组 RGB、Depth 等帧 |

### 1.3 时间对齐与空间对齐的区别

时间同步回答：

> 这张 RGB 图和这张 Depth 图是否在近似相同的采集时刻产生？

空间对齐回答：

> Depth 中像素 $(u_D,v_D)$ 对应的三维点，应该落在 RGB 图的哪个像素 $(u_C,v_C)$？

时间差很小并不代表空间坐标已经对齐；同样，空间重投影正确也不能补偿严重的采集时间差。专业的 RGB-D 质量评估必须分别检查这两个维度。

---

## 2. 输出数据结构与语义

每个成功解析的 Bag 目录包含以下主要文件：

| 文件 | 数据形式 | 用途 | 是否适合定量计算 |
|---|---|---|---|
| `rgb.mp4` | 有损视频 | RGB 预览、视觉模型输入 | 视任务而定 |
| `depth/depth_XXXXX.npz` | `uint16 [N,H,W]` | 原始深度数据 | **是** |
| `depth_preview.mp4` | TURBO 伪彩视频 | 快速观察深度层次 | 否 |
| `rgb_depth_overlay.mp4` | RGB 与对齐深度叠加 | 检查轮廓和遮挡关系 | 否 |
| `rgb_depth_matches.csv` | 逐帧表格 | 时间戳、帧号、深度块索引 | **是** |
| `camera_intrinsics.json` | JSON | 内参、畸变、外参 | **是** |
| `manifest.json` | JSON | 任务状态、统计量、输出索引 | **是** |

Depth NPZ 内部包含：

```python
data = numpy.load("depth/depth_00000.npz")
depth_raw = data["depth_raw"]       # [N, 576, 640], uint16
frame_index = data["frame_index"]   # [N], int64
timestamp_us = data["timestamp_us"] # [N], int64
```

原始深度到毫米值的换算为

$$
Z_{\mathrm{mm}}(u,v)
=d_{\mathrm{raw}}(u,v)\cdot s_D,
$$

其中 $s_D$ 是 `depth_scale_mm`。本批次中 $s_D=1.0\ \mathrm{mm/unit}$。

> [!IMPORTANT]
> `depth_preview.mp4` 和 `rgb_depth_overlay.mp4` 都经过伪彩映射和有损视频编码。任何距离、点云或几何计算都必须读取 NPZ 中的原始深度，不能从视频颜色反推深度。

---

## 3. Bag 数据提取原理

### 3.1 SDK 回放初始化

提取器使用以下 SDK 对象：

- `PlaybackDevice`：打开本地 Bag；
- `Pipeline`：建立回放处理管线；
- `Config`：启用 Color 和 Depth 流；
- `OB_FRAME_AGGREGATE_OUTPUT_ALL_TYPE_FRAME_REQUIRE`：尽量要求聚合结果同时具备所需流；
- `AlignFilter(COLOR_STREAM)`：将 Depth 映射到 Color 空间。

处理入口位于 [`extract_bag()`](../../program/extractor.py)。核心顺序为：

1. 检查 Bag 路径和提取参数；
2. 创建输出目录和 `depth/` 子目录；
3. 启动 Bag 回放管线；
4. 循环调用 `pipeline.wait_for_frames(100)`；
5. 从 FrameSet 中取得 ColorFrame 和 DepthFrame；
6. 解码 RGB，复制原始深度；
7. 记录帧号、设备时间戳和系统时间戳；
8. 通过 AlignFilter 生成 RGB 空间的对齐深度；
9. 写入视频、NPZ、CSV 和 manifest。

### 3.2 RGB 解码

RGB 帧根据 SDK 返回的像素格式转换为 OpenCV BGR 图像。输出宽高被裁剪为偶数，以满足常见视频编码器对图像尺寸的要求。

本批次 RGB 输出尺寸为

$$
W_C\times H_C=1920\times1080.
$$

### 3.3 原始深度提取

DepthFrame 的字节数据按照 `uint16` 解码并重排为

$$
D_{\mathrm{raw}}\in\mathbb{N}^{H_D\times W_D},
\qquad W_D\times H_D=640\times576.
$$

深度帧默认每 120 帧保存为一个 NPZ 块。分块能够：

- 避免单个文件过大；
- 支持按块随机访问；
- 降低任务中断导致全量文件损坏的风险；
- 通过 CSV 中的 `depth_chunk` 和 `depth_chunk_offset` 定位每一帧。

### 3.4 原子写入与失败状态

标定 JSON 和深度块先写临时文件，再通过原子替换写入正式文件。提取异常时，系统会生成 `failed` 或 `cancelled` 状态的 manifest，并记录：

- 错误信息；
- 已写帧数；
- 提取参数；
- 标定状态；
- 空间对齐状态。

这使批处理任务能够区分“尚未处理”“处理中断”和“成功完成”。

---

## 4. RGB-D 时间同步

### 4.1 时间差定义

对第 $i$ 个 FrameSet，设 RGB 和 Depth 的设备时间戳分别为
$t_i^{(C)}$ 和 $t_i^{(D)}$，定义有符号时间差

$$
\Delta t_i=t_i^{(D)}-t_i^{(C)},
$$

绝对时间误差为

$$
e_i=|\Delta t_i|.
$$

当前默认匹配阈值为

$$
\tau=50\ \mathrm{ms}.
$$

匹配标签规则为

$$
\mathrm{status}_i=
\begin{cases}
\text{matched}, & e_i\le\tau,\\
\text{delta\_exceeded}, & e_i>\tau.
\end{cases}
$$

### 4.2 统计指标

报告使用以下统计量：

$$
\operatorname{median}(e),\quad
P_{95}(e),\quad
P_{99}(e),\quad
\max(e).
$$

超阈值率定义为

$$
r_{\tau}
=\frac{1}{N}\sum_{i=1}^{N}\mathbb{1}(e_i>\tau).
$$

其中 $\mathbb{1}(\cdot)$ 为指示函数。

### 4.3 当前实现的语义注意事项

当前代码会为超阈值帧写入 `delta_exceeded`，但不会自动丢弃该帧。manifest 中的 `matched_frames` 实际表示“已写入 FrameSet 数”，而不是严格意义上“满足阈值的帧数”。

本批次中 `exceeded_count=0`，因此这一语义差异暂未影响实际统计，但建议后续将字段拆分为：

- `frames_written`；
- `matched_frames`；
- `delta_exceeded_frames`；
- `missing_by_frame_number`。

---

## 5. 相机内参、畸变与外参提取

### 5.1 标定参数来自哪里

在首次取得有效 RGB-D FrameSet 后，提取器调用：

```python
camera_param = pipeline.get_camera_param()
```

并将以下内容写入 `camera_intrinsics.json`：

- `rgb_intrinsic`；
- `depth_intrinsic`；
- `rgb_distortion`；
- `depth_distortion`；
- `depth_to_color_extrinsic`。

这说明外参并不是原 Bag 中不存在，而是早期提取程序只复制了同名侧车标定文件，没有从 Bag 回放管线补取完整变换。当前实现已经补充了这一过程。

### 5.2 内参矩阵

针孔相机内参矩阵定义为

$$
K=
\begin{bmatrix}
f_x & 0 & c_x\\
0 & f_y & c_y\\
0 & 0 & 1
\end{bmatrix}.
$$

其中：

- $f_x,f_y$：以像素为单位的水平、垂直焦距；
- $c_x,c_y$：主点在图像中的像素坐标。

本设备的关键内参为：

| 相机 | 分辨率 | $f_x$ | $f_y$ | $c_x$ | $c_y$ |
|---|---:|---:|---:|---:|---:|
| RGB | 1920×1080 | 1123.860107 | 1123.310669 | 949.312988 | 536.233643 |
| Depth | 640×576 | 505.200439 | 505.063263 | 324.808167 | 320.129517 |

RGB 和 Depth 的分辨率、视场和主点不同，因此不能通过简单的分辨率比例把深度像素映射到 RGB 像素。

### 5.3 畸变模型

令理想归一化坐标为 $(x,y)$，且

$$
r^2=x^2+y^2.
$$

对于包含 $k_1\ldots k_6$ 的有理径向模型，径向因子通常写为

$$
L(r)=
\frac{1+k_1r^2+k_2r^4+k_3r^6}
{1+k_4r^2+k_5r^4+k_6r^6}.
$$

加上切向畸变后：

$$
x_d=xL(r)+2p_1xy+p_2(r^2+2x^2),
$$

$$
y_d=yL(r)+p_1(r^2+2y^2)+2p_2xy.
$$

实际畸变枚举、参数顺序和投影方向应以当前 Orbbec SDK profile 为准。尤其 Depth 标定包含 $k_4,k_5,k_6$，不能只使用五参数 OpenCV 模型后便认为与 SDK 完全等价。

本设备的畸变参数如下：

| 相机 | $k_1$ | $k_2$ | $k_3$ | $k_4$ | $k_5$ | $k_6$ | $p_1$ | $p_2$ |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| RGB | 0.081247 | -0.108741 | 0.045245 | 0 | 0 | 0 | -0.0000215 | -0.0002975 |
| Depth | 18.179401 | 10.150935 | 0.416445 | 18.470875 | 16.343149 | 2.475532 | 0.0000692 | 0.0000508 |

### 5.4 Depth-to-Color 外参

Depth 坐标系中的三维点 ${}^{D}\mathbf X$ 变换到 Color 坐标系的公式为

$$
{}^{C}\mathbf X
=R_{D\rightarrow C}\,{}^{D}\mathbf X
+\mathbf t_{D\rightarrow C}.
$$

当前导出的原始旋转矩阵为

$$
R_{D\rightarrow C}=
\begin{bmatrix}
0.99440658 & 0.00030528 & 0.00197830\\
-0.00051248 & 0.99440849 & 0.10560033\\
-0.00193500 & -0.10560113 & 0.99440664
\end{bmatrix}.
$$

平移向量为

$$
\mathbf t_{D\rightarrow C}=
\begin{bmatrix}
-32.45316\\
-1.01074\\
2.35859
\end{bmatrix}\ \mathrm{mm}.
$$

平移基线为

$$
\|\mathbf t\|_2=32.55444\ \mathrm{mm}.
$$

### 5.5 外参双路径验证

[`verify_bag_extrinsics.py`](../../alignment_checks/verify_bag_extrinsics.py) 通过两条 SDK 路径读取外参：

1. `pipeline.get_camera_param().transform`；
2. `depth_profile.get_extrinsic_to(color_profile)`。

该脚本用于确认 Bag 回放上下文确实能够提供 Depth-to-Color 外参，而不是仅依赖外部 JSON。当前对 `camera_1_rgb_depth_001.bag` 的验证成功；后续重新打开 `003.bag` 时 SDK 报错，因此 003 的“当前可重复读取性”仍需单独处理。

---

## 6. Depth 到 RGB 的空间对齐原理

### 6.1 不能直接 resize 深度图

Depth 为 640×576，RGB 为 1920×1080。简单 `resize` 只改变矩阵尺寸，不会处理：

- 两个相机不同的光心位置；
- 不同焦距和主点；
- 镜头畸变；
- 近距离视差；
- 视场不重合；
- 多点映射到同一 RGB 像素时的遮挡关系。

因此，可信的空间对齐必须基于三维坐标变换。

### 6.2 深度像素反投影

对深度图像素

$$
\mathbf p_D=
\begin{bmatrix}
u_D & v_D & 1
\end{bmatrix}^{\mathsf T},
$$

先去除 Depth 镜头畸变，再使用 $K_D^{-1}$ 反投影：

$$
{}^{D}\mathbf X
=Z_DK_D^{-1}\mathbf p_D
=
\begin{bmatrix}
X_D & Y_D & Z_D
\end{bmatrix}^{\mathsf T}.
$$

展开后近似为

$$
X_D=\frac{u_D-c_{x,D}}{f_{x,D}}Z_D,
$$

$$
Y_D=\frac{v_D-c_{y,D}}{f_{y,D}}Z_D.
$$

### 6.3 坐标系变换

将三维点转换到 RGB 相机坐标系：

$$
{}^{C}\mathbf X
=R_{D\rightarrow C}\,{}^{D}\mathbf X
+\mathbf t_{D\rightarrow C}.
$$

设

$$
{}^{C}\mathbf X=
\begin{bmatrix}
X_C & Y_C & Z_C
\end{bmatrix}^{\mathsf T}.
$$

### 6.4 投影到 RGB 像素平面

归一化坐标为

$$
x_C=\frac{X_C}{Z_C},
\qquad
y_C=\frac{Y_C}{Z_C}.
$$

施加 RGB 镜头畸变后得到 $(x_{C,d},y_{C,d})$，最后使用 Color 内参投影：

$$
u_C=f_{x,C}x_{C,d}+c_{x,C},
$$

$$
v_C=f_{y,C}y_{C,d}+c_{y,C}.
$$

### 6.5 遮挡、空洞与视场裁切

多个 Depth 点可能投影到同一个 RGB 像素。此时通常使用 z-buffer：

$$
Z_C^*(u,v)=\min_{j\in\Omega(u,v)} Z_{C,j},
$$

其中 $\Omega(u,v)$ 表示映射到目标像素 $(u,v)$ 的所有深度点集合。更近的点应覆盖更远的点。

由于两个相机的观察位置不同，对齐结果必然可能出现：

- RGB 可见但 Depth 不可见的区域；
- Depth 可见但投影后落出 RGB 视场的区域；
- 物体边缘附近的空洞；
- 遮挡边界处的像素竞争。

这些现象不一定意味着算法错误，而是双目视差和离散采样的自然结果。

### 6.6 为什么优先使用 `AlignFilter`

项目采用

```python
align_filter = AlignFilter(OBStreamType.COLOR_STREAM)
aligned_frames = align_filter.process(frames).as_frame_set()
```

优先使用 SDK 的原因是：

- SDK 知道实际 stream profile 和标定模型；
- SDK 能正确处理厂商定义的畸变模型；
- SDK 内部实现重投影、采样和遮挡规则；
- 避免手工错误地交换外参方向或矩阵布局；
- 与设备官方点云和对齐行为保持一致。

提取器会检查 aligned Depth 与 RGB 尺寸是否相同：

$$
(W_A,H_A)=(W_C,H_C)=(1920,1080).
$$

如果尺寸不一致，任务直接失败，而不是静默 resize。

---

## 7. 深度预览与 Overlay 可视化

### 7.1 有效深度掩膜

设可视化深度范围为

$$
d_{\min}=20\ \mathrm{mm},
\qquad
d_{\max}=5000\ \mathrm{mm}.
$$

有效掩膜为

$$
M(u,v)=
\bigl(d_{\mathrm{raw}}(u,v)>0\bigr)
\land
\bigl(d_{\min}\le d(u,v)\le d_{\max}\bigr).
$$

无效深度不会覆盖 RGB。

### 7.2 对数深度归一化

线性映射 20–5000 mm 会把近距离工作区压缩到较少的色阶。当前使用对数归一化：

$$
q_{\log}(d)=
255\cdot
\frac{\log d-\log d_{\min}}
{\log d_{\max}-\log d_{\min}}.
$$

归一化结果裁剪到 $[0,255]$，再应用 OpenCV `COLORMAP_TURBO`。

对数映射提高了近距离深度差异的视觉可分辨性，但颜色变化不再与距离线性对应。因此，预览视频应该配合原始深度使用，而不应作为定量测量源。

### 7.3 RGB 与 Depth 叠加

设 RGB 图像为 $I_C$，深度伪彩图为 $C_D$，透明度为

$$
\alpha=0.45.
$$

在有效深度区域内：

$$
O(u,v)
=(1-\alpha)I_C(u,v)
+\alpha C_D(u,v).
$$

在无效区域内：

$$
O(u,v)=I_C(u,v).
$$

### 7.4 现有 10 段 Overlay 的处理差异

| 分段 | 当前处理方式 | 几何含义 |
|---|---|---|
| 001–002 | 重新打开 Bag，通过 SDK AlignFilter 生成 | 重新执行了空间对齐 |
| 003–010 | 保留旧 overlay 的几何，只转换 JET/线性颜色到 TURBO/对数颜色 | 没有重新计算几何映射 |

003–010 的颜色迁移近似过程为：

$$
O_{\mathrm{old}}
=(1-\alpha)I_C+\alpha J(q),
$$

先估计旧 JET 颜色

$$
\hat C_J
=\frac{O_{\mathrm{old}}-(1-\alpha)I_C}{\alpha},
$$

再搜索最近的 JET 色表索引

$$
\hat q
=\arg\min_q
\left\|\hat C_J-J(q)\right\|_2,
$$

最后将线性深度索引转换为对数 TURBO 索引并重新叠加。

该过程只用于改善观看效果，受到 MP4 压缩和半分辨率颜色恢复影响，不能用于恢复真实深度或证明新的空间对齐精度。

---

## 8. 对齐质量评估体系

### 8.1 第 0 层：文件与结构完整性

检查项目包括：

- manifest 状态为 `succeeded`；
- RGB、Depth、CSV、标定和 overlay 文件存在；
- 视频可解码；
- 视频帧数与 manifest 一致；
- RGB 和 aligned Depth 尺寸一致；
- NPZ 数组类型、形状和索引一致；
- 不存在临时输出残留。

这一层只能证明输出结构完整，不能证明时间或空间对齐正确。

### 8.2 第 1 层：时间同步评估

推荐指标：

- median、P95、P99、max 时间差；
- 超阈值率 $r_\tau$；
- 时间差随时间的漂移趋势；
- 相邻设备时间戳间隔；
- RGB 与 Depth 帧号是否同步跳变。

本批次的时间差统计表明：已保留 FrameSet 内部的 RGB 和 Depth 是稳定配对的。

### 8.3 第 2 层：帧提取完整性

设 CSV 实际保存帧数为 $N_{\mathrm{saved}}$，首末帧号为
$n_{\mathrm{first}}$ 和 $n_{\mathrm{last}}$，定义帧号跨度

$$
N_{\mathrm{span}}
=n_{\mathrm{last}}-n_{\mathrm{first}}+1.
$$

保留率为

$$
\rho_{\mathrm{keep}}
=\frac{N_{\mathrm{saved}}}{N_{\mathrm{span}}}.
$$

有效采样率为

$$
f_{\mathrm{effective}}
=\frac{N_{\mathrm{saved}}-1}
{t_{\mathrm{last}}-t_{\mathrm{first}}}.
$$

如果视频编码帧率为 $f_{\mathrm{video}}$，播放时间压缩倍率约为

$$
\gamma
=\frac{f_{\mathrm{video}}}{f_{\mathrm{effective}}}.
$$

本批次

$$
\gamma\approx\frac{30}{13.262}\approx2.26.
$$

### 8.4 第 3 层：外参矩阵健康度

理想旋转矩阵应属于特殊正交群 $SO(3)$：

$$
R^{\mathsf T}R=I,
\qquad
\det(R)=+1.
$$

定义正交误差

$$
\varepsilon_R
=\left\|R^{\mathsf T}R-I\right\|_F,
$$

以及行列式误差

$$
\varepsilon_{\det}
=\left|\det(R)-1\right|.
$$

本设备导出矩阵：

$$
\det(R)=0.9944085,
$$

$$
\varepsilon_R=0.0111516.
$$

其奇异值约为

$$
\sigma(R)
\approx[1.000000,\ 1.000000,\ 0.994409].
$$

因此该矩阵不是严格正交。通过 SVD

$$
R=U\Sigma V^{\mathsf T}
$$

可以构造最近的合法旋转矩阵

$$
R^*=UV^{\mathsf T}.
$$

当前计算得到

$$
\|R-R^*\|_F\approx0.00559.
$$

但是，在确认 SDK Python 绑定的矩阵布局、坐标方向和字段语义之前，不应自动用 $R^*$ 替换生产外参。

### 8.5 第 4 层：无标靶边缘对齐

可使用 RGB 边缘与对齐深度边缘的距离变换评估轮廓一致性。

设 RGB 边缘集合为 $E_C$，Depth 边缘集合为 $E_D$，RGB 边缘距离图为
$\operatorname{DT}(E_C)$，定义截断平均边缘误差：

$$
E_{\mathrm{edge}}
=\frac{1}{|E_D|}
\sum_{\mathbf p\in E_D}
\min\left(
\operatorname{DT}(E_C)(\mathbf p),
d_{\max}
\right).
$$

也可报告 P95 边缘距离：

$$
E_{\mathrm{edge},95}
=P_{95}
\left(
\left\{
\operatorname{DT}(E_C)(\mathbf p)
\mid \mathbf p\in E_D
\right\}
\right).
$$

该指标不需要标定板，但会受到以下因素影响：

- RGB 纹理边缘不一定对应深度突变；
- 反光、透明物体和黑色表面会产生无效深度；
- 双目遮挡边界天然存在视差；
- Canny 阈值和深度梯度阈值会影响结果。

因此它适合作为回归监控指标，不是几何真值。

### 8.6 第 5 层：标靶重投影精度

若使用棋盘格或 AprilTag，可在 RGB 图上得到真实角点 $\mathbf p_j^C$，并根据 Depth 平面、内外参得到预测角点 $\hat{\mathbf p}_j^C$。

像素重投影 RMSE 为

$$
\operatorname{RMSE}_{px}
=\sqrt{
\frac{1}{M}
\sum_{j=1}^{M}
\left\|
\hat{\mathbf p}_j^C-mathbf p_j^C
\right\|_2^2
}.
$$

还应报告：

$$
P_{95}(e_{px}),
\qquad
\max(e_{px}),
$$

并按距离、视场位置和相机温度分层统计。只有这一层才能较可信地给出“平均多少像素”“P95 多少像素”的空间对齐精度。

### 8.7 深度有效率

定义单帧深度有效率：

$$
\rho_D
=\frac{
\#\left\{(u,v)\mid d_{\mathrm{raw}}(u,v)>0\right\}
}{H_DW_D}.
$$

本次从每个 NPZ 块抽取首、中、末帧，共抽样 414 帧：

| 指标 | 数值 |
|---|---:|
| 平均有效率 | 67.02% |
| P05 | 64.71% |
| P95 | 68.83% |

深度有效率描述传感器在当前场景中的返回覆盖率，不等同于空间对齐精度。

---

## 9. 实际数据验证结果

### 9.1 全局汇总

| 指标 | 结果 | 解释 |
|---|---:|---|
| Bag 分段数 | 10 | 001–010 |
| 已保存 RGB-D 帧对 | 16,054 | CSV 实际行数 |
| RGB 帧号总跨度 | 36,448 | 各段首末帧号跨度之和 |
| 按帧号估计缺失帧 | 20,394 | 帧号跨度减去已保存帧数 |
| 帧保留率 | 44.05% | 只保留约 4.4 成原始帧号 |
| 有效采样率 | 13.262 FPS | 覆盖完整时间线但不是 30 FPS 全量 |
| 时间差中位数 | 1.075 ms | 已保存帧对 |
| 时间差 P95 | 1.083 ms | 已保存帧对 |
| 时间差 P99 | 1.086 ms | 已保存帧对 |
| 最大时间差 | 1.097 ms | 已保存帧对 |
| 超过 50 ms | 0 | 当前阈值无超限 |
| 抽样深度有效率 | 67.02% | 414 帧抽样 |

### 9.2 分段结果

| 分段 | 保存帧 | 帧号跨度 | 保留率 | 有效 FPS | $\Delta t$ P95 | $\Delta t$ Max | 深度有效率 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 001 | 1,610 | 3,644 | 44.18% | 13.302 | 1.085 ms | 1.091 ms | 64.90% |
| 002 | 1,631 | 3,644 | 44.76% | 13.475 | 1.086 ms | 1.093 ms | 65.00% |
| 003 | 1,637 | 3,645 | 44.91% | 13.523 | 1.083 ms | 1.089 ms | 66.26% |
| 004 | 1,634 | 3,645 | 44.83% | 13.498 | 1.082 ms | 1.097 ms | 68.10% |
| 005 | 1,635 | 3,645 | 44.86% | 13.507 | 1.081 ms | 1.089 ms | 67.89% |
| 006 | 1,639 | 3,645 | 44.97% | 13.541 | 1.080 ms | 1.089 ms | 67.93% |
| 007 | 1,532 | 3,645 | 42.03% | 12.656 | 1.079 ms | 1.093 ms | 67.99% |
| 008 | 1,570 | 3,645 | 43.07% | 12.970 | 1.079 ms | 1.084 ms | 68.39% |
| 009 | 1,527 | 3,645 | 41.89% | 12.615 | 1.079 ms | 1.093 ms | 67.47% |
| 010 | 1,639 | 3,645 | 44.97% | 13.541 | 1.078 ms | 1.085 ms | 66.39% |

### 9.3 结果解释

**时间同步结论。** 已保存 FrameSet 内，RGB 与 Depth 的设备时间差非常稳定，10 段之间没有明显漂移，最大差值仍仅约 1.1 ms。

**完整性结论。** 所有分段均覆盖约 121 s 的完整时间线，但每段仅保留 1,527–1,639 帧。帧号跨度约 3,645，说明大量 FrameSet 没有进入输出循环。

**可能原因。** 当前提取循环在单线程内完成 Bag 读取、RGB 解码、Depth 复制、AlignFilter、NPZ 压缩和三路视频编码。如果 PlaybackDevice 按实时速度推进，而处理速度低于源帧率，SDK 或管线可能丢弃中间帧。该解释符合现象，但属于诊断性推断，仍需使用“非实时回放”或生产者—消费者实验确认。

**下游影响。** 在修复前，数据仍可用于按时间戳驱动的稀疏帧分析，但不应假定相邻输出帧固定间隔为 $1/30$ s，也不适合直接从视频帧号计算速度、加速度或动作持续时间。

---

## 10. 建议质量门槛

以下门槛是工程建议，不是设备厂商保证值，应根据下游任务修订。

| 质量项 | 建议门槛 | 当前结果 | 状态 |
|---|---:|---:|---|
| 时间差 P95 | $\le 5$ ms | 1.083 ms | 通过 |
| 时间差 Max | $\le 10$ ms | 1.097 ms | 通过 |
| 50 ms 超限率 | 0 | 0 | 通过 |
| 帧保留率 | $\ge 95\%$ | 44.05% | **未通过** |
| 时间线覆盖率 | $\ge 99\%$ | 约 99.9% | 通过 |
| $|\det(R)-1|$ | $\le 10^{-3}$ | 0.00559 | **需复核** |
| $\|R^{\mathsf T}R-I\|_F$ | $\le 10^{-3}$ | 0.01115 | **需复核** |
| 深度有效率 | 场景基线监控 | 67.02% | 记录 |
| 标靶重投影 P95 | 建议 $\le 2$ px | 未测量 | **缺少证据** |

---

## 11. 局限性与不确定性

1. **没有标靶真值。** 当前 overlay 能用于人工观察轮廓，但不能证明达到某个像素级精度。
2. **原始旋转矩阵不是严格正交。** 需要核对 SDK Python 绑定、固件标定表示、矩阵布局以及两个外参读取接口的返回结果。
3. **`rejected_framesets=0` 不代表没有掉帧。** 它只表示“已经返回的 FrameSet 没有因为缺少 RGB 或 Depth 被代码拒绝”；没有返回给循环的帧不会被计数。
4. **深度有效率是抽样结果。** 414 帧覆盖各 NPZ 块首、中、末位置，但不是全部 16,054 帧的逐像素统计。
5. **003–010 的新颜色不是从 aligned uint16 depth 重新生成。** 它们保留旧几何，仅做可视化颜色迁移。
6. **视频编码帧率与真实采样间隔不一致。** `rgb.mp4` 和 overlay 按 30 FPS 编码，但输出时间戳对应约 13 FPS。
7. **当前未评估温漂和设备重装影响。** 外参可能随设备机械安装变化，重新安装后应再次验证。

---

## 12. 改进建议

### 12.1 第一优先级：消除 Bag 回放跳帧

建议按以下顺序实验：

1. 检查 SDK 是否支持关闭实时回放或启用非实时/尽快读取模式；
2. 将 FrameSet 读取和文件编码拆分为生产者—消费者；
3. 先无 overlay、无视频编码，仅统计帧号，确认是否能读取全量帧；
4. 逐项开启 RGB 编码、Depth 压缩、AlignFilter、overlay 编码，定位性能瓶颈；
5. 在 manifest 中新增 `expected_frame_span`、`missing_frame_count`、`retention_rate` 和 `effective_fps`；
6. 使用设备时间戳生成视频 PTS，或把视频 FPS 设置为真实有效采样率。

### 12.2 保存对齐后的定量深度

当前保存的是 raw Depth 和可视化 overlay。若下游模型需要 RGB 像素与深度逐像素对应，建议额外保存：

- `aligned_depth/depth_XXXXX.npz`；
- `aligned_depth_raw`，形状 `[N,1080,1920]`；
- `aligned_valid_mask`；
- 对齐后的 depth scale；
- 对齐方法、目标 stream 和 SDK 版本。

Overlay 仍只作为派生预览。

### 12.3 建立自动几何 QA

建议为每段固定抽样以下场景：

- 静态远景；
- 近距离手臂或工具；
- 明显桌沿和设备边缘；
- 快速运动；
- 遮挡边界；
- 低反射、黑色或反光物体。

自动报告至少应包含：

- RGB/Depth 时间差分布；
- 帧号间隔分布；
- 帧保留率；
- 深度有效率；
- 外参正交误差；
- 无标靶边缘距离；
- 标靶重投影 RMSE/P95/Max。

### 12.4 标定与版本管理

每份标定文件建议记录：

- 设备型号和序列号；
- 固件版本；
- SDK 版本；
- RGB/Depth stream profile；
- 提取接口；
- 设备安装状态；
- 标定或验证日期；
- 外参方向，例如 `Depth -> Color`；
- 旋转矩阵布局，例如 row-major。

---

## 13. 复现与检查命令

### 13.1 提取 Bag

```bash
conda activate "$(pwd)/.conda-env"

python -m program extract \
  INPUT.bag \
  --output "out put"
```

### 13.2 60 帧烟雾测试

```bash
python -m program extract INPUT.bag \
  --output "intermediate/smoke_test" \
  --max-frames 60
```

### 13.3 验证 Bag 外参

```bash
python alignment_checks/verify_bag_extrinsics.py INPUT.bag
```

脚本会输出：

- `pipeline_camera_param.rotation_row_major`；
- `pipeline_camera_param.translation_mm`；
- `stream_profile.rotation_row_major`；
- `stream_profile.translation_mm`；
- RGB/Depth 尺寸；
- 成功或错误状态。

### 13.4 运行自动测试

```bash
python -m pytest -q
```

当前相关测试结果为 13 项通过。测试主要覆盖标定数据解析、SDK 外参合并、manifest 字段和数据加载；尚未覆盖真实 Bag 的全量帧保留率和标靶几何精度。

---

## 14. 数据来源与代码索引

| 证据 | 路径 |
|---|---|
| 提取、时间统计、AlignFilter、伪彩和 overlay | [`program/extractor.py`](../../program/extractor.py) |
| CLI 与输出格式说明 | [`program/README.md`](../../program/README.md) |
| 外参双路径验证 | [`alignment_checks/verify_bag_extrinsics.py`](../../alignment_checks/verify_bag_extrinsics.py) |
| 外参验证说明 | [`alignment_checks/README.md`](../../alignment_checks/README.md) |
| 提取器测试 | [`tests/test_extractor.py`](../../tests/test_extractor.py) |
| 数据加载测试 | [`tests/test_data_loader.py`](../../tests/test_data_loader.py) |
| 全局审计结果 | `reports/rgbd_alignment_summary.csv` |
| 分段审计结果 | `reports/rgbd_alignment_segments.csv` |
| 标定审计结果 | `reports/rgbd_calibration_audit.csv` |

实际审计批次：

```text
out put/湖嗦_出餐工位/2026-07-10/
```

审计范围：`camera_1_rgb_depth_001` 至 `camera_1_rgb_depth_010`。

---

## 15. 最终结论

本项目已经具备一条完整的 RGB-D 提取和对齐链：从 Bag 回放取得同步 FrameSet，从 SDK 提取内参与 Depth-to-Color 外参，保存原始 `uint16` Depth，并通过 `AlignFilter(COLOR_STREAM)` 生成 RGB 像素空间中的深度叠加结果。

当前证据支持以下结论：

- 已保留 RGB-D 帧对的时间同步误差约为 1.1 ms；
- 外参已经能够从 Bag/SDK 提取并写入输出；
- SDK 对齐的目标坐标系和输出尺寸正确；
- 深度预览采用 TURBO 与对数归一化，近距离层次较旧 JET/线性方案更清晰；
- 现有 overlay 适合定性检查，但尚未完成标靶像素精度验证。

当前最需要解决的不是时间同步，而是 **Bag 回放提取仅保留约 44% 帧**。在该问题修复之前，所有依赖固定 30 FPS 的时序分析都应改为基于设备时间戳计算。随后应补充 aligned uint16 Depth 保存和棋盘格/AprilTag 重投影测试，才能形成可用于训练和几何测量的完整质量闭环。
