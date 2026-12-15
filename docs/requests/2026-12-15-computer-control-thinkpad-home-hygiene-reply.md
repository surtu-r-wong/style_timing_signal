# CC-HOME-20261215-04 回函 · ThinkPad 风格择时备份

2026-12-15　style_timing_signal 项目维护人致 Computer Control

四批均属本项目，原件已从 `/home/elfbob/backups/style_timing_signal/` 整体迁出。
今后由项目维护人统一保管在仓外的 `/home/elfbob/claude-code/deploy_backups/style_timing_signal/`，
目录权限为 `0700`。本次四批路径均相对该目录下的 `CC-HOME-20261215-04/`。

| 保留路径 | 核对结果与保留理由 | 复查条件 |
| --- | --- | --- |
| `2026-08-12-pre-backfill/` | 原清单 8/8 通过，八份 CSV 与本地历史版本一致。已在临时目录试恢复并复验。保留作首次补跑前的历史对照，不能用来恢复当前生产状态。 | 补跑追溯结束且能从其他留存版本恢复并通过原清单后，再评估留存。 |
| `2026-08-14-b3-formal-run/run-windows-formal/` | 原清单 32/32 通过。既有完整压缩包的大小、SHA-256 和 32 项内容均与登记清单相符。仓内只有 10 项核心材料。保留原件及取回证据。 | 归档迁移或考虑去重时，先复核完整包与原清单。两份都在本机，不能视为异机容灾。 |
| `2026-08-14-coldstore/backtest-output-b3/` | 原清单 2/2 通过。旧说明记载源已移除，项目工作树和本地 Git 对象中均未找到相同的两份结果。按唯一已知副本保留，连同说明和原清单共 4 件。 | 找到等价副本并通过原清单后再复查。旧说明中的冷藏期限不作为删除授权。 |
| `2026-09-23-wechat-push/` | 3 份服务和 1 份定时器文件均匹配历史版本。现行手册指定通过 Debian 旧发布版本回退，这四份只作为本机变更证据保留。 | 本机调试、历史回退取证需求结束后，复核对应历史版本能否完整重建。 |

完整包位于 `/home/elfbob/claude-code/deploy_backups/2026-08-21-style-timing-p0-evidence/b3-formal-run.tar.gz`，
登记清单为 `data_fixes/2026-08-01-b3-wind-share-capital-formal-archive/inventory.json`。两处均保持原状。

已先核验目标副本，再更新 `deploy/daily_signals/README.md` 的恢复路径，随后在同一文件系统内迁入原目录。
迁后按仓外总清单 `CC-HOME-20261215-04.sha256` 复验 50/50 通过，三份原清单均保留。
项目脚本中未发现向原路径写入的入口。已在 `AGENTS.md` 记录工作目录、受管输出和临时文件规则。

原项目路径已不存在，上级 `/home/elfbob/backups/` 未删除。未删除原件，未将备份或安装配置纳入 Git，
未改动线上作业或共享库。任何清理、生产变更或共享库操作均需另行授权。
