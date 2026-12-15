# 本项目的文件存放规则

- 运行脚本或测试前先确认工作目录和默认输出路径。用仓库根目录或脚本定位的项目路径，禁止在家目录顶层散放文件或新建临时目录，隐藏路径也一样。
- 日志和测试缓存放在项目的 `logs/`、`.pytest_cache/` 等受管目录。下载、发布包、状态和证据按用途归入项目目录。一次性文件用系统临时目录，测试优先用 `tmp_path`。ThinkPad 的 `output/` 是生产镜像，不用作临时目录或恢复目标。
- ThinkPad 上本项目的备份统一放在仓外的 `/home/elfbob/claude-code/deploy_backups/style_timing_signal/`，按日期和用途或请求编号分批保存。备份和实际安装的服务配置不得入 Git。保留及恢复步骤见 `deploy/daily_signals/README.md` 的「ThinkPad 本地备份与恢复」。
