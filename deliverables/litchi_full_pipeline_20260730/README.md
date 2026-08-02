# Litchi Data 全流程程序离线副本

本包包含数据上传、质检归档、D2C 对齐、输出验收、综合报告、结果查看、公网报告源码和必要 SDK。

本包不包含 `.git`、Git 历史或远端配置，不包含 Bag、NPZ、JPEG、MP4、CSV 台账、HTML 报告、虚拟环境、Node 模块、构建产物、`.env`、API Token、SSH 密钥、真实服务器地址、个人目录或部署数据库 ID。

支持环境：Ubuntu/Linux x86_64、Python 3.10。先执行 `conda env create -f environment.yml` 和 `conda activate robot-data-processing`，并安装 `ffmpeg rsync openssh-client`。完整 GUI 运行 `./run_gui.sh`，环境检查运行 `./run_self_check.sh`。网站源码位于 `public-report-site`，执行 `npm ci` 后构建。

---

# 现场 Bag 全流程入库与处理

\`python -m program workflow CONFIG.json\` 将现场目录中的 Bag 按门店／工位／日期完成：

1. 扫描并记录每个 Bag 的路径、大小、修改时间和 SDK 内记录时长；
2. 以文件大小、稳定时间和 Orbbec RGB-D 试读筛除坏 Bag；
3. 原子复制合格 Bag（及同名 \`_intrinsics.json\`）进入服务器原始库；
4. 保留采集会话的相对目录，运行 RGB-D 提取与 D2C 对齐；
5. 对每个输出运行独立完整性验收；
6. 持续更新门店级清单和全局汇总。

现场源文件始终不被移动、重命名或删除。未通过检查的 Bag 不会复制，只会记录在清单中，方便人工复核和重新采集。

## 配置

从 [full_workflow.example.json](configs/full_workflow.example.json) 复制配置并填写：

- \`incoming_root\`：挂载或传输完成后的现场数据总目录；
- \`server_root\`：分类服务器文件树的根目录；
- \`routes[].source\`：相对于 \`incoming_root\` 的一个门店来源目录；
- \`routes[].batch.metadata\`：门店、工位和采集日期；每个门店／工位／日期一条 route；
- \`quality\`：最小文件大小、文件写入完成后需稳定的时间，以及 SDK 试读超时。

同一批中有多个采集会话时，直接把会话目录放在 route 的来源目录下即可。流程会保留相对路径，所以不同会话中的 \`camera_1_rgb_depth_001.bag\` 不会相互覆盖。

## 执行

\`\`\`bash
conda activate "$(pwd)/.conda-env"
python -m program workflow configs/full_workflow.json
\`\`\`

首次接入或排查 SDK 环境时，可以暂时跳过 SDK 试读；正式入库请勿使用该选项：

\`\`\`bash
python -m program workflow configs/full_workflow.json --skip-sdk-probe
\`\`\`

也可以临时覆盖两个根目录，而不修改配置：

\`\`\`bash
python -m program workflow configs/full_workflow.json \
  --incoming-root /mnt/incoming --server-root /srv/robot-data
\`\`\`

## 服务器文件树与报告

\`\`\`text
<server_root>/
├── raw/<门店>_<工位>/<日期>/<采集会话>/camera_*.bag
├── processed/<门店>_<工位>/<日期>/<采集会话>/camera_*/
│   ├── rgb/, depth/, rgb.mp4, imu.csv
│   ├── rgb_depth_matches.csv, camera_intrinsics.json, manifest.json
├── reports/<门店>_<工位>/<日期>/
│   ├── bag_inventory.csv
│   ├── bad_bags.csv
│   ├── workflow_status.json
│   └── validations/<采集会话>/camera_*.json
└── reports/workflow_summary.json
    reports/workflow_summary.csv
    reports/report.html
\`\`\`

\`workflow_status.json\` 在扫描、归档、提取、验收后都会原子更新。它包含本门店的 Bag 数、各状态数、原始大小、SDK 已知时长、三层目录的实时文件数/大小，以及每个 Bag 的失败原因。根目录的 \`workflow_summary.*\` 将所有门店汇总，适合外部监控或后续看板读取。

\`report.html\` 是可离线打开的单文件综合报告，包含概览 KPI、店铺／摊位／日期统计、处理进度、场次明细和异常 Bag。每次运行工作流都会自动刷新，也可以只针对已有服务器文件树重新生成：

    python -m program report /srv/robot-data

旧世纪金源工作流目录同样可以直接生成新报告：

    python -m program report "/path/to/legacy-workflow" \
      --output "/path/to/legacy-workflow/report_current.html"

兼容模式会从旧目录中的 `analyze.py` 安全读取数据根路径，随后只读扫描目录、Bag 文件元数据、`bag_frame_manifest.json` 和 `result_complete.json`；不会加载可执行反序列化的 `scan_cache.pkl`，也不会打开 Bag 二进制内容。重复检测按唯一 Bag 去重，任一次 `reject_entire_video` 均按坏 Bag 统计。


## GUI 与分阶段运行

启动数据工作台：

    python -m program gui

GUI 使用左侧固定模块导航，项目不再堆在同一页：

- “项目总览”：展示从现场采集到报告查看的完整数据流，并说明各模块输入和输出。
- “00 数据上传”：扫描移动硬盘录制目录，选择摊位，过滤小 Bag，并通过 rsync 上传到旧世纪金源分类文件树；任务状态默认沿用旧 TUI 台账 `~/upload-tool/log/upload_log.csv`。
- “01 全流程调度”：执行传输质检、分类归档、D2C、验收和统计分析。
- “02 D2C 批量解析”：对指定 Bag 独立补处理，不必运行整条工作流。
- “03 综合统计报告”：针对标准服务器树或旧 `data restore` 生成 HTML 报告。
- “04 结果查看”：浏览 processed 批次、RGB-D 结果和标签信息。

打开“全流程”页后，选择配置文件，可勾选入库质检、分类归档、D2C 提取、输出验收和统计分析中的任意阶段。运行完整流程会按固定依赖顺序执行全部阶段。

现场硬盘接入后的上传步骤：

1. 打开“00 数据上传”，确认 SSH 服务器和远端文件树根目录。
2. 选择本批次摊位；日期默认从 `camera_glove_recording_YYYYMMDD_*` 读取。
3. 扫描录制目录或使用“跨盘批量选择”扫描 `/media`。队列表会显示 Bag 数、源数据大小和将被过滤的小 Bag 数。
4. 选择部分任务后启动只运行所选任务；未选择时运行全部等待任务。
5. 在“历史台账”中复核完成、失败、取消、中断、传输量和异常原因；失败/中断任务可恢复为新任务。

上传使用 `--partial --append-verify` 续传和 SSH 连接复用。为兼容旧 TUI，默认排除小于 1 GiB 的 `.bag`，成功后写 `.upload_success`；取消页面中的成功标记选项即可保持源盘只读。没有 Bag 或全部 Bag 被过滤时任务会失败，不会误标完成；后续全流程质检仍负责 SDK 试读和完整性判定。

打开“综合报告”页，可以不运行其他阶段而直接检查已有文件：

1. “数据或工作流目录”选择标准服务器根目录，或旧工作流目录 `data restore`。
2. 输出文件会自动设置；旧工作流默认写入 `report_current.html`，不会覆盖原来的 `report.html`。
3. 点击“生成 / 刷新报告”。扫描在后台线程运行，GUI 不会卡死；完成后默认自动打开报告。
4. 需要持续监控时勾选“实时更新”，默认每 60 秒重新统计一次；可在 15～3600 秒之间调整。刷新任务不会重叠，若上一次扫描尚未完成，只会排队一次后续刷新。
5. 实时模式生成的 HTML 会按同一周期自动重新载入。报告采用临时文件原子替换，浏览器不会读到写了一半的页面；关闭 GUI 后定时统计随之停止。

服务器通过 NFS 挂载且上传或解析正在运行时，建议保持 60 秒或更长的刷新周期，避免频繁全树扫描与数据传输争用磁盘和网络。
4. 扫描期间只读取目录、文件元数据和 JSON，不打开 Bag 内容，也不加载 `scan_cache.pkl`。

命令行同样支持阶段选择：

    python -m program workflow configs/full_workflow.json --stages intake archive
    python -m program workflow configs/full_workflow.json --stages validate analyze

当现场目录已离线时，extract 可从 raw 文件树恢复，validate 和 analyze 可从 processed manifest 恢复。每个阶段的输入、输出、耗时、统计和错误位于 reports/<门店_工位>/<日期>/stages/。

仓库测试数据的真实验收与分析结果见 alignment_checks/workflow_experiment/EXPERIMENT_REPORT.md。
