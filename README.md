# Git 文件历史查询的性能优化

用户打开代码托管平台的文件历史页时，后端需要找出哪些提交改动过该路径。本项目在 curl 8.10.1 的完整 Git 历史上重放 16 个文件的查询，测量 **每秒完成查询数**和**请求从到达到返回的 P95 延迟**。两个可独立切换的优化分别是 Git 的变更路径 Bloom 索引和使用多核的四进程并发调度。

[中文研究报告](REPORT.md) · [逐轮数据](results/batches.csv) · [逐请求数据](results/requests.csv) · [正确性验证](results/verification.json)

## 实测结果

| Apple M2，16 个查询同时到达 | 基线吞吐 | 组合吞吐 | 吞吐倍数 | 请求 P95，基线 → 组合 |
| --- | ---: | ---: | ---: | ---: |
| 首次八轮 | 3.08 次/秒 | 38.04 次/秒 | **12.35×** | 11.62 → 0.61 秒 |
| 从空目录复跑八轮 | 3.58 次/秒 | 37.33 次/秒 | **10.42×** | 4.95 → 0.71 秒 |

两次共 1,024 次正式查询，返回的有序提交列表均与关闭整个提交图的参考查询逐字节一致。报告列出单独启用索引或并发的对照结果、索引开销和批次间波动。[首次实测](results/summary.csv) · [完整复跑](results/repeat/summary.csv)

## 复现

在 macOS 或 Linux 上准备 Git 和 Python 3。实测版本为 Git 2.47.0 和 Python 3.13.0。首次运行需要访问 GitHub 以下载固定的 curl 历史。Python 脚本只使用标准库。进入本仓库后运行：

```sh
sh reproduce.sh
```

脚本拉取并校验完整历史，分别构建普通索引和带路径过滤器的索引，预热后执行八轮对照实验，最后汇总吞吐、延迟和子进程 CPU 时间。每次运行写入新的 `reruns/` 子目录。再次运行会复用下载的 Git 对象，并重新构建、验证两个索引。

只复算已提交的数据，可运行 `python3 summarize.py results`。若要逐步执行，可用以下命令在一个新的目录中记录本次测量：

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
| [run.json](results/run.json) | 软硬件环境、实验参数、计时边界与运行顺序 |
| [preparation.json](results/preparation.json) | 数据集版本、索引构建开销、Trace2 开关验证 |
| [trace.json](results/trace.json) | 独立诊断查询记录的 Bloom 判断计数 |
| [summary.csv](results/summary.csv) | 各配置吞吐、P50/P95、CPU 成本与加速比 |

## AI 辅助说明

项目在 macOS 27.0（Apple M2）上使用 ChatGPT 桌面客户端 26.1120.50957 中的 OpenAI Codex，随附的 Codex CLI 版本为 `0.171.0-alpha.13.2`。作者向 Codex 提供了课程要求和选题约束。Codex 据此选择 Git 工作负载、设计四组对照、编写并执行脚本、核对原始数据并起草研究报告。

性能测量由 Git 2.47.0 和 Python 3.13.0 标准库在本机执行。复现入口 `sh reproduce.sh` 直接调用已提交的脚本，所有请求、配置、执行顺序和校验规则均可查看。复现实验无需安装 Codex、调用模型或配置 API 密钥。[测量环境及参数](results/run.json)
