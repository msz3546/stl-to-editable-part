# 原生重建和验收

## 运行环境

Python 3.10+、NumPy、Open CASCADE 的 `OCP` 绑定、Windows PowerShell 5.1 和本机 SolidWorks。已验证环境是 Python 3.12、`cadquery-ocp-novtk==7.9.3.1.1`、SolidWorks 2025 SP5.0。先验证可用的 Python 能导入 NumPy 和 OCP。已有局部依赖可通过 `--ocp-path` 指定。SolidWorks 默认由安装信息定位，也可用 `--sw-root`。依赖和网格排查见 [重建与排查](reconstruction.md)。

## 续接任务

原生控制采用 [隔离 Python 与桌面会话](python-com-control.md) 的已验证路线。模块可导入、COM 可连接、建模可用和几何验收是不同检查；连接成功后仍按下文完成模型验证。遇到沙箱附着失败，先按宿主授权流程核对正常 Windows 会话，避免把会话隔离误判为 STEP 损坏。

`--prepare-only` 在 `--work-dir/mesh-stage/` 生成供测量的 `geometry.step`、`geometry.json` 和记录源 STL 哈希、单位及孔处理选项的 `mesh-request.json`。三个文件在临时目录完整生成后一起提交；准备失败或进程中断后可以直接重试。以命令输出中的 `step` 和 `geometry_report` 路径为准。旧版本工作目录中的完整缓存仍可原地复用；已有不完整的旧缓存不会被自动删除，请换新工作目录。准备过程可独立运行。实测后用相同源与选项加 `--plan`，重用中间 STEP。变更单位、孔径或输入后使用新的工作目录。

- `--holes auto` 尝试恢复脚本支持的圆孔。 `--holes require` 适合明确必须恢复的可识别直通孔。 `--hole-diameter-mm` 只在原孔实测与指定直径吻合时采用。 `--holes keep` 保留源孔分面作为工作几何。若用户明确要求平滑孔或圆角，检查 `geometry.json` 与实际 B-Rep，继续重建仍有分面的指定位置。
- 自动恢复支持两张平行开口面之间、单组轴向的直通孔，包括斜轴；原生 `plan.json` 的拉伸仍限 X/Y/Z 基准面。孔报告提供世界坐标的 `start_mm`、`end_mm` 和 `axis_direction`。更新转换器后若要尝试新的恢复能力，使用新的工作目录；完整旧缓存仍按原结果复用。
- 若脚本在 STEP 导入处停止，从本机桌面打开准备命令输出的 `step` 文件，保存为 `imported.SLDPRT`，以相同参数加 `--imported-part imported.SLDPRT` 重跑。脚本在工作副本上断开 3D Interconnect 链接，并核对导入实体与 STEP 的外包尺寸和体积。不要把另一件形状相近的零件当作基线。
- 从工作 STEP 测量轮廓并写建模计划。用 `--plan plan.json` 重建，有指定模板时加 `--template part.prtdot`。每次原生尝试有自己的 `native-*` 子目录，包含独立基线、运行日志和验证预览。
- 如果模型已有经过实测验证的复杂曲面基线，或需要旋转、放样、钣金、多实体等超出这条脚本路线的特征，直接使用本技能的 SolidWorks 辅助脚本或原生 CAD 操作。保持源网格、曲面基线和交付零件之间可核验的几何对应。

## 复用已验收结果

转换脚本通过 SolidWorks 验收后，在对应 `native-*` 目录写入 `verified-result.json` 并输出其路径。把记录和同目录的 `editable.SLDPRT` 一起保留。再次交付同一几何和验收结果时，可以直接复制以前通过验收的文件。入口核对源 STL 和零件的 SHA-256、源单位及孔处理选项。

```powershell
& '<技能目录>\scripts\run-on-windows.ps1' -Source '.\零件.stl' `
    -Destination '.\零件-副本.SLDPRT' -Units mm `
    -ReuseVerified '<上一任务的 native-目录>\verified-result.json'
```

复用要求信任原任务的验收记录。只有当原来的验收覆盖本次要求时才复用。源 STL、单位、孔设置、建模意图或验收要求变化时，应重建。已有由旧版或自定义脚本产生的零件时，可使用该任务保存的方案重新运行支持它的建模脚本并验收。

## 原生特征计划

含数字、刻字或密集轮廓时，先按 [文字与批量重建](native-reconstruction-performance.md) 选择原生文字、连续曲线和合适批次；当前 JSON 拉伸计划只支持折线与圆，不能把它当作连续字形曲线重建器。需要样条、椭圆或草图文字时使用经实测的原生 API 路线。

用 Open CASCADE 等几何内核读取工作 STEP 的 B-Rep，截取主轮廓、提取直线边界、测量孔轴与半径。将可编辑参数落实到原生特征，区分左右镜像几何。试图恢复原设计尺寸时，用来源尺寸或拟合偏差说明依据。

`plan.json` 使用世界坐标，单位 mm。 `axis` 为 0=X、1=Y、2=Z，分别使用右视、上视、前视基准面。所有草图点在相应世界坐标为 0 的基准面上。 `low` 和 `high` 给出特征沿该轴的起止坐标。 `polygons` 由有序轮廓点组成，脚本闭合首尾。 `circles` 中每项为 `[x,y,z,r]`。首个特征为凸台，随后可添加凸台或切除。

```json
{
  "features": [
    {"name":"底板","axis":2,"low":0,"high":6,"cut":false,
     "polygons":[[[0,0,0],[30,0,0],[30,20,0],[0,20,0]]]},
    {"name":"通孔","axis":2,"low":0,"high":6,"cut":true,
     "circles":[[10,10,0,3],[20,10,0,3]]}
  ]
}
```

## 验收

辅助脚本 [solidworks-part.ps1](../scripts/solidworks/solidworks-part.ps1) 需由 Windows PowerShell 5.1 的 STA 模式执行。`--plan` 使用 `RebuildValidate`，在同一 SolidWorks 连接里保存、关闭并重开候选，再使用和 `Validate` 相同的验收流程。验收要求单一有效实体、完全定义且有驱动尺寸的草图和关联特征，检测剩余导入主体，并做几何基线的双向实体差。`Audit` 可单独列出尺寸名、草图和实体信息。临时改动可以指定 `--edit-dimension 'D1@草图名'`，默认尝试代表性驱动尺寸，通过双向实体布尔差检查形状变化（移动孔位即使总体积不变也可通过），并回读尺寸及恢复后的几何，按配置体积容差确认恢复原值。关键孔径、曲面和设计参数还应按用户要求单独核对。预览默认写到原生工作目录，可用 `-NoPreview` 跳过截图。

默认包围盒允许差 0.001 mm，体积及双向布尔差容差 0.01 mm³。先按源 STL 精度、真实几何变化及用户需求判断是否调整，记录依据。适用情况下核对最终孔轴、直径、深度、圆角半径和连接。回读通过后只交付最终 SLDPRT。

直接调用 `solidworks-part.ps1 -Mode Validate` 或 `-Mode RebuildValidate` 时也会默认选择代表性驱动尺寸；省略或传入空的 `-EditDimension` 不会跳过尺寸验收。可显式指定尺寸名。供后续脚本解析的边界、体积及圆柱参数日志始终使用小数点，不受 Windows 区域设置影响。

`Prepare/Validate` 默认输出精简几何摘要；显式 `-Mode Audit` 才枚举尺寸名和圆柱信息。摘要保留实体、体积和边界字段，原有草图、布尔差及尺寸恢复检查仍执行。显式驱动优先定位所属草图，自动驱动最多尝试八个候选。

## 原生验收回归测试

运行 `python -m unittest discover -s tests -p "test_native*.py" -v`。测试在 Windows .NET Framework 编译器下抽取并执行实际 C# 验收方法和入口，使用 API 替身，并覆盖小数逗号区域设置及默认尺寸验收；它不验证 SolidWorks COM 绑定、完整互操作编译或真实几何内核，仍需本机 SolidWorks 实测。

## SolidWorks 2025 SP5 实机回归

2026-12-05 在 SolidWorks 2025 SP5.0（33.5.0）上以 30×20×6 mm 偏置通孔板完成实机回归。孔中心从 X=10 mm 改至 9.5 mm 时总体积保持不变，双向实体差约 23.93735 mm³，修复后可通过驱动验收。恢复后尺寸回读正确、双向实体差为 0；孔径修改、无变化拒绝、保存重开及 RebuildValidate 流程通过。NaN 和异常恢复分支另有 API 替身回归，其他版本和零件仍按任务验证。

2026-12-06 使用同一合成通孔板的独立副本，在 SolidWorks 2025 SP5.0 上以 `de-DE` 数字格式直接运行 `Validate`，省略 `-EditDimension`。默认尺寸试改、读回及几何恢复检查通过；边界、体积和圆柱参数日志仍使用小数点，可由 Python 导入检查读取。NaN 拒绝和其他入口参数分支继续由回归测试覆盖。

同日新增的方向无关孔恢复通过 OCP 实际 STEP 写入/回读测试，覆盖 X/Y/Z、斜轴、反向轴、多个孔和厘米单位。SolidWorks 2025 的 STEP API 导入对照中，旧版 Y 轴与新版 X/斜轴样本均出现 `LoadFile4 error=1`、`OpenDoc7 error=1024`；本轮未完成这些新 STEP 的 SolidWorks 原生导入验收，继续使用上文的桌面导入回退。该限制不等同于 OCP 回读失败，也不能据此宣称斜轴原生特征已验证。

2026-12-07 增加隔离 Python 的原生建模实测：Python 3.12.16（64 位）、pywin32 312、comtypes 1.5.0 在正常 Windows 会话连接同一 SolidWorks 2025 SP5 实例，创建 30×20×6 mm、Ø6 mm 通孔板。保存重开、两张完全定义草图、3 个驱动尺寸及无 Fix 检查通过。原生验收试改孔尺寸，双向实体差约 16.540485 mm³，恢复后为 0。该结果验证 Python 控制路线，未重新验收前述斜轴 STEP 导入样本。

补充性能回归使用同版本的独立 20×12×2 mm、Ø2 mm 偏置通孔板：精简 `Prepare/Validate`、显式详细 `Audit`、保存重开、两张完全定义草图、驱动尺寸试改和恢复通过。回归测试另验证摘要不枚举尺寸名或曲面对象、重复草图只审计一次、显式驱动不扫描无关草图，以及自动候选扫描有界。API 替身测试与实机证据分别记录，不把前者当作 CAD 内核验证。
