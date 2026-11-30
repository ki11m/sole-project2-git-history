# Git 文件历史查询的性能优化

用户打开代码托管平台的文件历史页时，后端需要找出哪些提交改动过该路径。本项目在 curl 8.10.1 的真实提交记录上，对同样的 16 个文件分别查询**最近 20 条**和**完整历史**，测量每秒完成查询数和从请求到达到返回的 P95 延迟。两个可独立切换的优化分别是 Git 的变更路径 Bloom 索引和使用多核的四进程并发调度。

[中文研究报告](REPORT.md) · [两种查询对照表](results/depth/comparison.csv) · [最近 20 条的逐请求数据](results/depth/recent20/requests.csv) · [完整历史的逐请求数据](results/depth/full/requests.csv)

## 最近 20 条与完整历史

| 配置 | 完整历史吞吐（次/秒） | 最近 20 条吞吐（次/秒） | 完整历史 P95（毫秒） | 最近 20 条 P95（毫秒） |
| --- | ---: | ---: | ---: | ---: |
| 串行基线 | 2.03 | 6.02 | 22,716.5 | 9,778.5 |
| 仅索引 | 7.52 | 19.26 | 4,248.7 | 2,688.2 |
| 仅并发 | 4.85 | 18.12 | 5,331.3 | 1,699.8 |
| 索引及并发 | 26.39 | 118.34 | 2,176.4 | 272.2 |

同一配置内比较，组合优化下查最近 20 条的吞吐达到查完整历史的 **4.48 倍**，含排队的 P95 从 **2.176 秒降至 0.272 秒**。八轮共 1,024 次正式查询，逐项通过有序提交列表校验。[配对实验数据](results/depth/) · [研究报告第 7 节](REPORT.md#7-最近-20-条与完整历史的配对实验)

## 早期完整历史实验

| Apple M2，16 个查询同时到达 | 基线吞吐 | 组合吞吐 | 吞吐倍数 | 请求 P95，基线 → 组合 |
| --- | ---: | ---: | ---: | ---: |
| 首次八轮 | 3.08 次/秒 | 38.04 次/秒 | **12.35×** | 11.62 → 0.61 秒 |
| 从空目录复跑八轮 | 3.58 次/秒 | 37.33 次/秒 | **10.42×** | 4.95 → 0.71 秒 |

两次共 1,024 次正式查询，返回的有序提交列表均与关闭整个提交图的参考查询逐字节一致。报告列出单独启用索引或并发的对照结果、索引开销和批次间波动。[首次实测](results/summary.csv) · [完整复跑](results/repeat/summary.csv)

## 复现

在 macOS 或 Linux 上准备 Git 和 Python 3。实测版本为 Git 2.47.0 和 Python 3.13.0。首次运行需要访问 GitHub 以下载固定的 curl 历史。Python 脚本只使用标准库。进入本仓库后，用以下命令重跑两种查询的配对实验。

```sh
sh reproduce.sh --compare-depths
```

脚本拉取并校验完整历史，分别构建普通索引和带路径过滤器的索引，预热后执行八轮对照实验。每次运行写入新的 `reruns/` 子目录，其中 `full/` 和 `recent20/` 保存两种查询的时间记录、诊断数据和校验结果，`comparison.csv` 汇总两者的吞吐与 P95。再次运行会复用下载的 Git 对象，并重新构建、验证两个索引。

已有原始数据时，可用 `python3 compare_depths.py results/depth` 离线复算配对对照表。单独复现早期完整历史实验可运行 `sh reproduce.sh`，或用以下命令分步执行。

```sh
python3 prepare.py --work .work
python3 bench.py --work .work --out reruns/manual
cp .work/preparation.json reruns/manual/
python3 summarize.py reruns/manual
```

## 实验材料

| 文件 | 用途 |
| --- | --- |
| [prepare.py](prepare.py) | 固定数据版本，验证完整性，测量建索引时间和空间 |
| [paths.txt](paths.txt) | 16 个真实文件路径，每行对应一个请求 |
| [bench.py](bench.py) | 构造参考答案、切换四组配置、交错执行、验证每次输出 |
| [summarize.py](summarize.py) | 从原始时间记录复算指标，核对请求数与提交列表摘要 |
| [compare_depths.py](compare_depths.py) | 核对两种查询的配置、顺序、结果前缀，汇总两种查询的吞吐和 P95 |
| [run.json](results/run.json) | 软硬件环境、实验参数、计时边界与运行顺序 |
| [preparation.json](results/preparation.json) | 数据集版本、索引构建开销、Trace2 开关验证 |
| [trace.json](results/trace.json) | 独立诊断查询记录的 Bloom 判断计数 |
| [summary.csv](results/summary.csv) | 各配置吞吐、P50/P95、CPU 成本与加速比 |
