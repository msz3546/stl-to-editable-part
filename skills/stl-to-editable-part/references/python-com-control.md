# 隔离 Python 与 SolidWorks 桌面会话

## 环境选择

原生 CAD 控制优先复用工作区内已验证的 64 位 `.venv-solidworks\Scripts\python.exe`，使用 `pywin32` 和 `comtypes`。先选解释器，再运行依赖检查；不要因为 PATH 或宿主 Python 缺包就重复安装。环境路径改变、包导入失败或更换 Windows 会话时重新检查。

已有安装授权时直接创建环境；尚未授权且确实缺少依赖时，说明用途并取得安装授权。以实际可用的 64 位基础 Python 替换下面的路径：

```powershell
$basePython = 'C:\path\to\python.exe'
& $basePython -m venv .venv-solidworks
$swPython = Join-Path (Get-Location).Path '.venv-solidworks\Scripts\python.exe'
& $swPython -m pip install --only-binary=:all: 'pywin32==312' 'comtypes==1.5.0'
& $swPython -m pip check
```

这两个版本是本轮实测组合。不要把虚拟环境、个人路径、用户 CAD 或会话日志加入仓库。无需为虚拟环境运行全局 `pywin32_postinstall` 或修改 COM 注册。NumPy/OCP 属于网格阶段，按需在单独解释器/依赖目录检查；只安装 COM 库并不能满足 `convert_part.py` 的网格依赖。

## 只读连接检查

先打开任务所需的 SolidWorks，再用同一解释器运行：

```powershell
& $swPython '<技能目录>\scripts\solidworks\probe-python-com.py' --version 2025
```

检查器只附着已有实例，不新建文档、启动额外 CAD 或更改设置。`status=connected` 要求两个库读到相同 PID 和 Revision，且模块来自所选虚拟环境。它不代表特定建模或导入操作已经通过验证。

若安装了 SolidWorks 主自动化技能，其脚本目录使用 `scripts\probe-python-com.py`；建模可复用 `SolidWorksSession`、`sw_part`、`fully_define_sketch` 和 `sw_review`。本技能已有的 PowerShell/C# 原生重建与验收入口继续适用于实测的计划。

## Windows 会话与权限

COM 控制脚本需要访问用户实际运行 SolidWorks 的 Windows 交互会话。连接失败时先确认实例是否就绪、请求的年份、运行账户/会话与工作文件可读性。沙箱中出现 `MK_E_UNAVAILABLE` / `SW_INSTANCE_NOT_READY`，而桌面 SolidWorks 已就绪时，遵循当前宿主的授权流程，在允许的正常 Windows 会话重试一次；已有同范围授权继续沿用。不要把失败直接归因于文件损坏，也不要反复 `Dispatch` 创建新实例。

正常会话仍无法连接时，保留错误码并停止同一路径重试。不要用注册表修改、管理员重启或 COM 缓存清理来代替定位。连接恢复后再做导入、实体数量和几何检查；`LoadFile4 error=0` 也不能证明得到可用的闭合实体。

## 建模与复核

普通草图、拉伸、切除等通过 Python COM 和已有封装执行，原生 C#/C++ 专用路径按相应能力选用。CAD 写操作串行进行。只处理本轮登记的文档，保留用户已打开的其他模型。

新环境或控制路线首次使用时，在独立测试件上验证草图、拉伸/通孔、完全定义及驱动尺寸、保存重开和尺寸恢复，并查看实际预览。模型交付继续要求对应几何基线、重建检查与任务要求的尺寸试改；重复同一已验证环境时不必每次重做演示件。

2026-12-07 实测：Windows 64 位 Python 3.12.16、pywin32 312、comtypes 1.5.0，连接 SolidWorks 2025 SP5（33.5.0）。Python 创建 30×20×6 mm、Ø6 mm 通孔板；两张草图完全定义，3 个草图尺寸均为驱动尺寸，无 Fix，保存重开后为 1 个有效实体。C# 原生验收随后试改孔尺寸，双向实体差约 16.540485 mm³，恢复后为 0。该测试不代表复杂曲面、所有 SolidWorks 版本或所有 STEP 导入路径已通过。
