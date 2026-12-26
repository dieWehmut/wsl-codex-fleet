# wsl-codex-fleet

在 Windows 上运行一个命令，整批任务进入指定 WSL 发行版，由 Linux 里的 Python 协调独立的 `codex exec` 进程。提示经标准输入传递，Windows 端不读取 Linux 登录密钥。默认只读，关闭原生多代理，沿用 Linux 用户的模型配置。

项目内附带 MIT 许可的 [codex-fleet](https://github.com/dieWehmut/codex-fleet) 源码快照及 [文件摘要](vendor/manifest.json)。无需分别安装两个仓库。DSH 用户还可以参考 [dsh-codex-fleet](https://github.com/dieWehmut/dsh-codex-fleet)。

## 从 Windows 开始

需要 Windows 的 Python 3.10 及以上、可运行的 WSL 发行版，以及该发行版内的 Bash、Python 3.10 及以上和已登录的 Linux Codex CLI。仓库放在 Windows 本地盘，默认映射为 `/mnt/<盘符>`。使用自定义挂载路径时，直接在 Linux 内运行。

```powershell
wsl.exe --list --verbose
python -B .\bridge.py --distro Ubuntu-22.04 --json doctor
python -B .\bridge.py --distro Ubuntu-22.04 --json run .\examples\read-only.json --dry-run
python -B .\bridge.py --distro Ubuntu-22.04 --json run .\examples\read-only.json --jobs 2 --run-id audit01 --state .\.fleet
```

将示例发行版替换为本机已安装的名称，按需添加 `--user worker`。也可用 `.\wsl-codex-fleet.ps1` 或 `.\wsl-codex-fleet.cmd` 代替 `python -B .\bridge.py`。首个真实批次会消耗模型额度。通过当前会话的 PATH 可以从项目目录调用这个命令。

```powershell
$env:Path = "$((Get-Location).Path);$env:Path"
wsl-codex-fleet --distro Ubuntu-22.04 --json status audit01 --tasks
wsl-codex-fleet --distro Ubuntu-22.04 --json read audit01 api
wsl-codex-fleet --distro Ubuntu-22.04 --json cancel audit01
```

默认在当前目录使用 `.fleet`。优先将 `--state` 指向发行版内专用私有目录，避免共享盘暴露模型回答。查询、读取与取消使用相同的发行版、用户和状态根。批次在前台运行，可在另一终端执行 `status` 和 `cancel`。不自动结束已有 WSL 实例或操作其他进程。

## 大批量派发

准备 UTF-8 JSON 数组。每条任务带唯一的 `id` 或 `name` 和非空 `prompt`。可以指定 `timeoutMs`、`cwd`、`sandbox`。支持绝对盘符路径、Linux 绝对路径和相对 `--cwd` 的路径。UNC 与设备路径会被拒绝。

```json
[
  {"id":"inspect","cwd":"/tmp/review-a","prompt":"Inspect the exported API. Do not edit."},
  {"id":"unit","cwd":"D:\\projects\\isolated-test","prompt":"Add one regression test for empty input.","sandbox":"workspace-write"}
]
```

写任务必须另加 `--allow-write`，并使用预先建立的互不重叠的独立目录。程序不会切换分支、清理目录或自行重试。运行前确认每条任务的权限、费用和产出范围。

```powershell
python -B .\bridge.py --json run tasks.json --jobs 16 --min-free-mib 4096 --worker-mib 512 --stagger-ms 150 --ephemeral --allow-write --dry-run
```

去掉 `--dry-run` 才派发。并发上限可显式设定，默认 4。`--min-free-mib` 读取 WSL 内存，不反映 Windows 主机全部压力。请同时检查主机剩余内存。每个状态根目录只允许一个在运行的批次。跨根、跨发行版和跨机的任务需要调用方统一去重。进程计数包含正在等待服务响应的进程，不能用来证明服务端并行推理数量。

在小批次中估测一个完整进程及其工具的内存峰值，再用 `--worker-mib` 填写留有余量的估计值。预检会给出 `admission_limit`。例如 WSL 可用 8192 MiB、保留 4096 MiB、每项 512 MiB，则同时最多 8 个。启动中的进程也会占用名额，每次补派前都会重新检查可用内存。这项预算无法约束子进程实际内存增长。预检与正式运行之间若资源发生变化，以运行时读数为准。

## WSL 内直接使用

此版本内置 [codex-fleet 0.3.0 的固定提交](https://github.com/dieWehmut/codex-fleet/tree/98087071ff0001bf62558de054077fdd4e221bd9)。可给 `run` 加 `--elastic --wait-memory-ms 900000`，让内存恢复后继续补位。并发上限由 `--jobs`、当前可用内存与每个任务的保守预算共同确定。WSL 里看到的可用量可能大于 Windows 宿主机余量，同时启用两边的舰队时需为彼此留出预算。

在原生 Windows 上派发 Qoder CLI CN 工作，使用同一仓库提供的 [qodercn-fleet](https://github.com/dieWehmut/codex-fleet/blob/main/QODER-CN.md)。这条 WSL 入口仍只调用 Linux Codex。两个入口共享清单基础字段，使用独立的默认状态目录。

```bash
./wsl-codex-fleet --json doctor
./wsl-codex-fleet --json run examples/read-only.json --dry-run
python3 -B -m unittest discover -s tests
```

在 Windows 端可设置进程环境变量 `FLEET_TEST_WSL=1` 与 `FLEET_TEST_DISTRO`，再执行 `python -B -m unittest discover -s tests`。集成测试使用模拟子进程，不发模型请求。登录检查只读取本机 CLI 状态。更完整的计数口径、返回码和选项见 [通用命令说明](https://github.com/dieWehmut/codex-fleet#readme)。
