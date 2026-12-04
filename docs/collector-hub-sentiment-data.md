# A 股股吧情绪数据接入说明

核对日期 2026-12-04。数据由同机的 `collector_hub` 保存。适用于 `style_timing_signal` 的离线风格择时研究，可作为盘后情绪特征或现有策略的对照变量。

## 可直接使用的日度数据

本地 SQLite 为 `/home/elfbob/claude-code/collector_hub/store/sentiment/sentiment.sqlite3`，表名 `market_daily`。同一快照的 CSV 为 `/home/elfbob/claude-code/collector_hub/store/sentiment/market_daily.csv`。两者均可本地只读接入。

本机当前的 91stock 快照截至 **2026-11-23**，共 9,665 行。含股吧口径各指数均从 **2025-10-14** 开始，每个指数有 271 条交易日记录。

| 指数 | `scope` | 有效股吧情绪分 | 纯行情情绪分与同期收盘价覆盖 |
|---|---|---:|---|
| 上证指数 | `sh000001` | 271 | 2016-11-23 至 2026-11-23，2,428 条 |
| 深证成指 | `sz399001` | 271 | 2016-11-23 至 2026-11-23，2,428 条 |
| 创业板指 | `sz399006` | 271 | 2016-11-23 至 2026-11-23，2,428 条 |
| 科创 50 | `sh000688` | 261，缺测 10 天 | 2021-07-16 至 2026-11-23，1,297 条 |

| 字段 | 定义 |
|---|---|
| `day` | 北京时间交易日，格式 `YYYY-MM-DD`。 |
| `source`、`scope` | 供应商和指数代码。当前来源为 `91stock`。 |
| `basis`、`method` | `price_social` 对应 `market-90-social-10-v1`。 `price_only` 对应 `market-only-six-factor-ema-v1`。 |
| `social_score` | 0–100 的股吧情绪分。只在 `price_social` 中读取，并用 `social_available = 1` 筛选有效值。 |
| `social_sample`、`social_available` | 上游股吧抽样条数和可用标记。不可用时 `social_score` 可能仍有中性占位，提取独立股吧特征时置为缺失。 |
| `score` | 0–100 的发布分。`price_social` 的当日原始分为 90% 行情分加 10% 股吧分，发布分再用 25% 当日原始分加 75% 上一交易日发布分做平滑。`price_only` 仅用行情因子。 |
| `close` | 对应指数的收盘点位。含股吧系列的行情源为新浪财经，纯行情系列的行情源为腾讯财经。 |
| `bundle_version`、`file_sha256` | 上游整包版本时间和原 JSON 的 SHA-256。可用 `file_sha256` 对应 `archives/91stock-<sha256>.json` 和 `imports.sha256`。 |

表的唯一键为 `(day, source, scope, basis, method)`。同一天可同时有两种口径。取长历史时可选 `price_only`，检验股吧情绪的增量价值时用 `social_score`，并以共同日期上的现有行情特征为对照。创业板指与上证指数的情绪差可作为观察成长股相对大盘情绪的代理，风格组合收益仍来自本项目现有标的。

上游算法 `https://91stock.cn/method.html`

公开数据包 `https://91stock.cn/market_bundle.json`

## 只读接入示例

下面代码生成以 `signal_date` 为索引的四指数情绪面板，以及一个可选的情绪差特征。科创 50 缺测的日期继续保留缺失值。

```python
import sqlite3
from contextlib import closing
from pathlib import Path

import pandas as pd

db = Path.home() / "claude-code/collector_hub/store/sentiment/sentiment.sqlite3"
with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
    panel = pd.read_sql_query(
        """
        SELECT day AS signal_date, scope,
               CASE WHEN social_available = 1 THEN social_score END AS forum_score,
               social_sample, social_available, bundle_version, file_sha256
        FROM market_daily
        WHERE source = '91stock'
          AND basis = 'price_social'
          AND method = 'market-90-social-10-v1'
        ORDER BY day, scope
        """,
        conn,
        parse_dates=["signal_date"],
    )

features = panel.pivot(index="signal_date", columns="scope", values="forum_score").sort_index()
features["chinext_minus_sse"] = features["sz399006"] - features["sh000001"]
```

## 交易日对齐与回测

- 91stock 的股吧抽样截至当日 15:00，综合分使用当日收盘数据。上游通常在北京时间 16:35 发布，18:10 可能补漏。以实际数据可见时间为准。将 `signal_date` 按项目完整交易日历映射到下一实际交易日，再按策略的执行时点做可用性检查。
- 本仓 `backtest/README.md` 说明，旧基线的 `position.shift(1)` 虽把收益记到下一行，收盘对收盘口径仍等价于信号日收盘成交。这个口径会给盘后特征计入尚未可执行的收益。用次日开盘成交时需使用实际开盘价。只用收盘数据时，可用次日收盘成交，第一笔完整收益从次日收盘起算。
- 当前已归档的长历史和股吧历史来自一次整包快照，可用于回溯探索。整包的 `bundle_version` 适用于整个文件，逐日原始发布时间和历史修订情况在本快照中未知。需要严格的点时回放时，从 `archives/` 按实际取得时间选择当时已归档的版本，并保留对应文件哈希。例子是本机于北京时间 2026-11-24 09:53:15 导入这份快照，因此本机的前向记录无法支持当天开盘使用这次导入。
- 离线比较请报告共同样本区间、每个指数的可用率和缺测处理。整段股吧数据仅约一年，适合初步同窗对照和前向观察。

## 底层数据、附加档案与更新

- 本地 SQLite 的 `posts` 保存东财股吧帖子的发帖时间、标题和来源。`scores` 中的 `guba-text-v1` 按北京时间自然日聚合，含多空方向与追涨、恐慌、新手表达比例。首批覆盖 2026-11-23 至 2026-11-24，共 1,045 条帖子和 6 个指数日分数，均为部分采集。可用 `collection_runs` 核对覆盖。采集和评分说明见 `/home/elfbob/claude-code/collector_hub/sources/sentiment/README.md`。
- Mendeley 研报评论原件在 `/home/elfbob/claude-code/collector_hub/store/sentiment/archives/mendeley-tf3cc4bv7p-v1.csv`。共 139,708 条研报记录，研报发布日期为 2005-07-05 至 2023-12-26。评论为聚合文本，缺少单条评论时间。可用于文本研究，日度点时特征应使用带真实发帖时间的数据。来源 Jiaqi Li，CC BY 4.0，`https://data.mendeley.com/datasets/tf3cc4bv7p/1`。
- 91stock 更新入口在 `collector_hub` 根目录执行 `python3 -m sources.sentiment fetch-91stock`。导入会保留原 JSON 和导入记录。需导出新 CSV 时执行 `python3 -m sources.sentiment export market_daily`。本说明的接入方式为读取本地数据文件。

## 股吧帖数与五日波动率的前向观察

2026-12-04 北京时间 16:02 冻结了两套线性模型，预测中证 500 和中证 1000 日收益等权组合的波动率。信号日记为 T，按下一交易日收盘进入。实际波动率取 T+2 至 T+6 五个收盘对收盘日收益的样本标准差，单位为日波动率。日期依据 `public.trading_calendar.sfe`，两条指数收盘价只读自 `stock_selector.index_daily`。任一腿缺价时等数据齐备后再评分。

基准模型采用 T 日绝对收益、过去 5 日和 20 日波动率、上证／深成／创业板三只指数的供应商纯行情分均值。股吧模型额外加入三只指数各自 `log(1 + social_sample)` 的等权均值，要求三个股吧当日均可用。两套模型均含截距。训练特征日为 2025-10-14 至 2026-11-13，共 265 日，最后一个训练标签在 2026-11-23 收盘已实现。系数、逐日训练输入和原始快照哈希均保存在 `backtest/output/forward/20261204-forum-volatility/model.json`。前向观察固定系数，以相同日期的平均绝对误差为主指标。

| 样本 | 基准误差 | 加帖数后误差 | 解释 |
|---|---:|---:|---|
| 原快照后半段 136 个预测日 | 0.6764 个百分点 | 0.6495 个百分点 | 此处逐日扩展训练，仅使用当时已到期的标签。相对改善 3.98%，连续 10 日成块重抽 5,000 次的 95% 区间为 −2.43% 至 +7.54%。 |
| 新快照补见的 11-24、11-25 两个信号日 | 1.5934 个百分点 | 1.2752 个百分点 | 按冻结系数回算。两个五日窗口重叠四日，两个模型均低估了这一段波动。 |

12-04 北京时间 15:59:16 取得的归档覆盖至 12-03。与 11-23 归档重叠的 271 日中，三只股吧的有效抽样数和三指数纯行情分均值逐日相同。新增八个信号日。首次核算时，项目两条指数行情均更新到 12-03，已有两个完整标签。12-03 信号的成交截止为 12-04 15:00，首份归档已迟到，故启动时的前向记录为零。

本机用户定时器 `style-forum-volatility.timer` 按北京时间周一至周五 18:30 采集，09:45 补采。原始文件及实际到档回执保存在该研究目录的 `source/`。在交易日历规定的 T+1 收盘前取得数据并写出的首份预测进入 `predictions/`，到期后把两套模型的预测误差写入 `outcomes/`。重跑保留首次预测和首次完整评分。研究结果独立保存于本地。

在仓库根目录运行以下命令。定时服务已限制内存和计算线程。

```bash
# 核对触发时间和最近一次执行结果
systemctl --user list-timers --all style-forum-volatility.timer
journalctl --user -u style-forum-volatility.service -n 30 --no-pager

# 对已冻结的预测评分，输出已记录、已到期及待评分数量和两套模型的误差
(ulimit -v 2000000; OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python3 -B -m backtest.forum_volatility score)
```

`historical` 复算原快照的扩展训练结果，`bridge` 按本地最新归档列出 11-23 以后的事后估计。手工运行 `systemctl --user start style-forum-volatility.service` 可立即抓取及核算一次。

## 单独用股吧情绪做方向择时

2026-12-04 检验了两条只做多或空仓的规则。输入为上证、深成、创业板三个股吧有效 `social_score` 的算术均值。反向规则以此前 60 个交易日为参照，跌至 20% 分位或以下买入，升至 80% 分位或以上清仓，中间维持仓位。跟随规则在当日情绪的 5 日均值高于 20 日均值时持仓，其余时间空仓。使用前一份 11-23 归档计算原窗，后续归档补充新日期。两个归档重叠的 813 个股吧日分数逐一相同。

目标为中证 500／1000 日收益等权的现货指数代理。T 日盘后决策，T+1 收盘调仓，第一笔收益从 T+1 收盘算到 T+2 收盘。每个评估窗口按现金开始和结束，进出单边各收 3bp，现金收益取零。固定仓位对照取该规则在同一窗口的实际平均仓位，用于分解历史收益。为两条规则提供相同评价日期，原快照开头 60 个交易日仅作预热。

| 规则 | 211 日平均仓位 | 211 日策略净收益 | 等仓位基准净收益 | 前 75 日超额 | 后 136 日超额 |
|---|---:|---:|---:|---:|---:|
| 极端反向 | 52.1% | −16.80% | −15.83% | −4.32 个百分点 | +5.94 个百分点 |
| 情绪均线跟随 | 46.9% | −10.43% | −14.29% | −4.45 个百分点 | +5.93 个百分点 |

原窗信号日为 2026-01-08 至 11-23，5 月 7 日开始后段。全窗满仓净收益为 −29.41%。跟随规则全窗相对等仓位多得 3.86 个百分点，提高至单边 10bp 后只剩 0.95 个百分点。将同一仓位序列逐日循环平移，32.2% 的对齐方式取得至少同样高的跟随规则毛择时收益。此项比较和前后分段均属于历史诊断。

新增六个已实现收益的信号日为 11-24 至 12-01，收益截至 12-03 收盘。反向规则仅持有两个交易日，分别取得 +7.92% 和 +4.41% 的标的收益；跟随规则在这个窗口落后等仓位基准 5.85 个百分点。这批数据在 12-04 才首次归档。独立方向信号的稳定性仍需逐日按时留样验证。

实现位于 `backtest/forum_direction.py`，完整逐日账为 `backtest/output/forum_direction_20261204.csv`，包括情绪分、移动阈值、两套仓位、成交日和收益截止日。复算命令如下。

```bash
(ulimit -v 2000000; OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python3 -B -m backtest.forum_direction)
```
