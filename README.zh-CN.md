# nb1 Homebrew tap

[English](README.md)

通过 Homebrew 安装 **nb1**，在本机控制 **blink(1)**：

```sh
brew tap b1ug/tap
brew install b1ug/tap/nb1
nb1 version --json
nb1 list
nb1 server --devices YOUR_DEVICE_SERIAL
```

打开 <http://127.0.0.1:5885/demo/> 即可使用内嵌英中调试器。页面、3D 预览和 API 都在同一个程序内，无需 Node 服务或浏览器 USB 授权。Preview 可选，Play 才控制实体灯。

## 安装范围

[Formula](Formula/nb1.rb) 从指定标签的 nb1 源码编译，使用 Homebrew 提供的 Go（至少 1.27.4）和本机 C 编译器。Mac 要求 macOS 15 或更新；Linux 以 Homebrew 支持的构建环境为准。这是源码安装，尚未提供预编译 bottle。GitHub 预编译 CLI 的 glibc 2.38 门槛不能直接套用于每个本机源码构建，具体依赖以安装后的二进制和 Homebrew 系统要求为准。

CLI 帮助、错误与诊断消息在不同语言环境下仍保持英文；内嵌调试器有独立英中切换。`NO_COLOR=1` 禁用终端样式。应用源码最低要求 Go 1.25.8，Formula 使用上方列出的较新构建工具链。

运行 `nb1 mcp` 即可启动 stdio MCP。升级已有 Agent 时，将可执行程序从 `nb1-mcp` 改为 `nb1`，并在原有参数前加上 `mcp`。从 v0.1.4 起，nb1 支持按设备选择 `reject`、`queue` 与 `preempt` 播放策略，并提供受保护的 MK2 Flash 上电预设重置（`nb1 device reset SERIAL [off|rainbow|starlight|fireflies]`）。可在与安装版本相同的[发布页](https://github.com/b1ug/nb1/releases)单独下载 Agent Skill。

从 v0.1.5 起，运行 `nb1 playback status` 可查看服务的[播放策略](https://github.com/b1ug/nb1/blob/v0.1.5/docs/playback-policy.zh-CN.md)。旧配置默认全天允许播放。升级前请备份原程序、配置和内容库。v0.1.4 无法读取含 `playback` 的配置，回退前请先恢复原配置。

默认端口从 8931 迁至 5885。已显式配置的监听地址和客户端地址优先生效，迁移时请一并更新。

安装不会自动启动 server 或注册服务。初次体验可直接保留前台 `nb1 server`。需要后台用户服务时显式执行：

```sh
nb1 service install --devices YOUR_DEVICE_SERIAL
nb1 service start
nb1 service status
```

`service install` 配置登录加载；未指定 `--start` 时，不立即启动。Mac 使用 LaunchAgent，Linux 使用 systemd 用户服务。没有用户 systemd manager 的 Linux 容器无法托管该服务，但仍可前台运行 server。当前没有 `brew services` 集成。

## 选择设备

daemon 可以持有多个已配置设备。CLI 控制命令未显式指定目标时，优先使用配置中的默认设备；否则按 serial 字节序选择首个在线设备。配置多只设备时，自动选择会在 stderr 提示配置数量与所选 serial。这是 serial 排序，不是 USB 插入顺序。可用 `--device SERIAL` 另选设备。目标忙碌或显式目标缺失时，不会静默改到另一只灯。内嵌工作台在刷新或切换语言后保留当前选择，包括离线目标。

## 升级与卸载

```sh
brew update
brew upgrade b1ug/tap/nb1
nb1 service status
# 准备好切换已经运行的托管进程时，显式重启：
nb1 service stop
nb1 service start
```

Formula 把服务注册绑定到稳定的 Homebrew `opt` 路径。升级安装包不会自动重启 daemon、改写用户配置或替换已保存颜色／Pattern。卸载正在托管的服务前，先运行 `nb1 service uninstall --stop`，再运行 `brew uninstall nb1`。

## 发布来源

[Formula](Formula/nb1.rb) 指定版本、源码校验值和提交。[各版来源记录](releases/)包含生成输入以及核验过的 Release、标签、源码树、归档、生成脚本、模板和配方摘要。只有首版 v0.1.0 采用过四项限定摘要的修正。后续版本均直接使用已发布生成脚本的原始输出。

源码构建时会关闭 Go 自动识别版本库的功能，以免读到父目录所在仓库的提交。从 v0.1.5 起，`nb1 version --json` 的 `build.revision` 显示编译时写入的源码提交，`build.modified` 保持为 `unknown`。请对照安装版本的来源记录核对提交。

准备工具先校验公开 Release、tag、源码归档中每个 Git blob，再运行对应版本的 renderer：

```sh
python3 scripts/prepare_formula.py \
  --input /absolute/path/approved-release.json \
  --output-dir /absolute/path/new-nb1-formula-review
```

仅发布准备需要 Python 3.11+ 和 Ruby，输出必须是新的本地目录。工具不会安装、发布或启动服务。

## 后续版本的更新提议

[Propose a stable nb1 update](.github/workflows/propose.yml) 每天 05:23 UTC 检查最新公开正式版，也可在 `main` 手动运行。要求注释标签指向 Release 明确指定的提交。默认只在发现新版时生成保留 14 天的审阅包，内含 Formula、发布输入和来源记录。版本相同或更早时不更新。只读作业将源码归档与标签对应的 Git 树逐项核对，并要求生成器摘要与当前 Tap 记录一致。生成器变化时需要人工审阅和准备。

只有 Ruby 模板变化时，仍会生成审阅包，定时任务暂停创建 PR。请审阅来源记录中指定提交的 `packaging/homebrew/nb1.rb.in`，核对其 SHA-256 与工作流提示和来源记录一致。通过审阅后，手动运行时在 `reviewed_template_sha256` 输入准确摘要。

自动开 PR 需要另行启用。取得授权后，在仓库设置中勾选 **Allow GitHub Actions to create and approve pull requests**，并把仓库变量 `NB1_PROPOSE_UPDATES` 设为 `true`。定时任务即可提议更新，手动运行还需勾选 **Open a pull request**。独立作业验证审阅包后，只在新分支 `automation/nb1-vX.Y.Z` 提交上述三个文件。若有更新 PR 在审或该分支已有已关闭的 PR，则跳过。若分支创建成功但未能开 PR，请先核对分支状态。工作流不会覆盖已有分支。

若 GitHub 对[工作流创建的 PR](https://docs.github.com/en/actions/concepts/security/github_token) 提示 **Approve workflows to run**，请按提示批准 CI 运行。合并前再核对校验和、CI 结果及涉及版本的文档。工作流不会批准或合并 PR、发布版本或重启服务。

## 验证

```sh
python3 -B -m unittest discover -s tests -v
```

单元测试只用 mock HTTP 和合成归档，不访问 USB 或用户配置。Mac／Linux 原生 CI 编译真实发布源码，执行 Formula 无 USB 测试，检查安装版本与来源，并验证离线 daemon。软件检查通过不等于实体 USB、MK3、登录或重启验收通过。

[nb1 v0.1.5 发布说明](https://github.com/b1ug/nb1/releases/tag/v0.1.5) · [Homebrew 系统要求](https://docs.brew.sh/Installation)
