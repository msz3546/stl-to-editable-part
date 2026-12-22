# 原生重建和验收

## 原件与交付范围

重建前按 [原件一致性与装配交付](source-consistency.md) 保留源文件、组件实例和坐标变换，确定单件或总装交付范围。3MF 项目中的装配配置与打印排盘分别处理；原件已有明确装配布局且用户未限定只交付散件时，需要恢复总装及引用零件。下文单件脚本的验收不包含 3MF 项目解析、装配位置或运动配合检查，这些必须补充任务证据。

## 运行环境

Python 3.10+、NumPy、Open CASCADE 的 `OCP` 绑定、Windows PowerShell 5.1 和本机 SolidWorks。已验证环境是 Python 3.12、`cadquery-ocp-novtk==7.9.3.1.1`、SolidWorks 2025 SP5.0。先验证可用的 Python 能导入 NumPy 和 OCP。已有局部依赖可通过 `--ocp-path` 指定。SolidWorks 默认由安装信息定位，也可用 `--sw-root`。依赖和网格排查见 [重建与排查](reconstruction.md)。

## 续接任务

对[等厚开口盒、整件圆角和双截面放样](native-surfaces.md)可用 `-FitEnvelope auto` 直接生成计划并验收。每次拟合创建独立的 `fit-*` 目录。失败后可用已通过的拟合文件和 `-Plan` 续接。二进制 STL 的区域读取器会分块检查退化面，报告总数和最多十个从 0 开始的原始面号。先核查这些位置及附近的拓扑。

多实例时可在当前进程设置环境变量 `STL_TO_PART_SW_PID` 为已核实的空闲 SolidWorks 实例进程号。指定后各建模阶段仅连接该实例，找不到、正在执行命令或已有文档时停止。未指定时沿用原有的连接方式。

原生控制采用 [隔离 Python 与桌面会话](python-com-control.md) 的已验证路线。模块可导入、COM 可连接、建模可用和几何验收是不同检查；连接成功后仍按下文完成模型验证。遇到沙箱附着失败，先按宿主授权流程核对正常 Windows 会话，避免把会话隔离误判为 STEP 损坏。

`--prepare-only` 在 `--work-dir/mesh-stage/` 生成供测量的 `geometry.step`、`geometry.json` 和记录源 STL 哈希、单位及孔处理选项的 `mesh-request.json`。三个文件在临时目录完整生成后一起提交；准备失败或进程中断后可以直接重试。以命令输出中的 `step` 和 `geometry_report` 路径为准。旧版本工作目录中的完整缓存仍可原地复用；已有不完整的旧缓存不会被自动删除，请换新工作目录。准备过程可独立运行。实测后用相同源与选项加 `--plan`，重用中间 STEP。变更单位、孔径或输入后使用新的工作目录。

- `--holes auto` 尝试恢复脚本支持的圆孔。 `--holes require` 适合明确必须恢复的可识别直通孔。 `--hole-diameter-mm` 只在原孔实测与指定直径吻合时采用。 `--holes keep` 保留源孔分面作为工作几何。若用户明确要求平滑孔或圆角，检查 `geometry.json` 与实际 B-Rep，继续重建仍有分面的指定位置。
- 默认测量基线调用 `paired` 引擎，仅自动恢复两张平行开口面之间、单组轴向的直通孔，包括斜轴；原生 `plan.json` 的拉伸仍限 X/Y/Z 基准面。孔报告提供世界坐标的 `start_mm`、`end_mm` 和 `axis_direction`。更新转换器后若要尝试新的恢复能力，使用新的工作目录；完整旧缓存仍按原结果复用。
- 若脚本在 STEP 导入处停止，从本机桌面打开准备命令输出的 `step` 文件，保存为 `imported.SLDPRT`，以相同参数加 `--imported-part imported.SLDPRT` 重跑。脚本在工作副本上断开 3D Interconnect 链接，并核对导入实体与 STEP 的外包尺寸和体积。不要把另一件形状相近的零件当作基线。
- 从工作 STEP 测量轮廓并写建模计划。用 `--plan plan.json` 重建，有指定模板时加 `--template part.prtdot`。每次原生尝试有自己的 `native-*` 子目录，包含独立基线、运行日志和验证预览。
- 如果模型已有经过实测验证的复杂曲面基线，或需要旋转、放样、钣金、多实体等超出这条脚本路线的特征，直接使用本技能的 SolidWorks 辅助脚本或原生 CAD 操作。保持源网格、曲面基线和交付零件之间可核验的几何对应。

## 复核后续接

保存重开、强制重建及试改恢复后，脚本统计每张草图和整件的唯一尺寸。超过 100 的技术复核由执行者完成。遇到未知计数或验收失败时应查明原因并重验，不能填入估计值。

1. 出现 `pending-review.json` 时，候选 `editable.SLDPRT` 留在本次 `native-*` 目录。此时不会写出交付件或 `verified-result.json`。
2. 比较阵列、镜像、关系约束、较少截面和曲线等方案。若可简化，修改计划后重新建模。确需保留时，填写同目录 `dimension-review.json` 的 `decision` 为 `retain`，`reason` 写明几何需求，`alternatives_checked` 用非空字符串数组列出比较结果。保留生成的 `counts` 和 `part_sha256` 原值。
3. 按原来的 STL、单位和孔设置续接。脚本校验源文件、候选零件、日志和各范围尺寸数量，不会再次打开 CAD。执行者仍须判断理由是否成立，脚本只能检查记录完整性和一致性。

```powershell
& '<技能目录>\scripts\run-on-windows.ps1' -Source '.\零件.stl' `
    -Destination '.\零件-可编辑.SLDPRT' -Units mm `
    -ResumeReview '<本次 native-目录>\pending-review.json'
```

## 复用已验收结果

对有 `native_export_sha256` 的任务还需保留同目录的 `native-export.step` 和 `native-export.json`。复用时核对导出报告、导出件、零件、源 STL、光滑基线的哈希关联及双向采样。采样时只合并坐标完全相同的查询，计算统计值时还原每次出现的权重。旧版记录若无导出证据，只能说明旧版已检查的范围。需要重开导出复测时重新执行建模验收。

转换脚本通过 SolidWorks 验收后，在对应 `native-*` 目录写入 `verified-result.json` 并输出其路径。把第 2 版记录、同目录的 `editable.SLDPRT` 和 `02-rebuild-validate.log` 一起保留。旧版记录缺少最终尺寸证据，须按原计划重新验证。再次交付同一几何和验收结果时，可以直接复制以前通过验收的文件。入口核对源 STL 和零件的 SHA-256、源单位及孔处理选项。

```powershell
& '<技能目录>\scripts\run-on-windows.ps1' -Source '.\零件.stl' `
    -Destination '.\零件-副本.SLDPRT' -Units mm `
    -ReuseVerified '<上一任务的 native-目录>\verified-result.json'
```

复用要求信任原任务的验收记录。只有当原来的验收覆盖本次要求时才复用。源 STL、单位、孔设置、建模意图或验收要求变化时，应重建。已有由旧版或自定义脚本产生的零件时，可使用该任务保存的方案重新运行支持它的建模脚本并验收。

## 已验证光滑基线与自动计划

盒体与主轴孔、斜孔的 CSG 报告可按 [CSG 与原生参数扩展](csg-native.md) 生成 `plan.json`。交汇圆角及样条放样见[整件拟合与原生重建](native-surfaces.md)。使用 `--plan` 时通过 `--verified-geometry-step`、`--verified-geometry-report` 传入同一光滑基线。检查来源、单位、STEP 哈希与完整光滑门禁，确认每张 CAD 面的内部采样数和两个方向的实际最大偏差。旧报告若缺少这些数据，应重新生成。STEP API 导入失败时按桌面导入副本回退。

## 原生特征计划

先识别重复孔、刻度、槽与对称结构，按实际几何选择种子特征加原生阵列或镜像，并核对数量、间距与位置。当前 JSON 拉伸计划没有阵列和镜像指令，需使用已验证的原生接口另建特征；循环画轮廓不能作为已创建阵列的证据。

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

### 端面依附圆孔字段

主轴圆切除可用 `from_face: min|max`、`direction: -1|1`、`end_condition: blind|through_all`。轮廓坐标仍按所选轴为 0 的虚拟基准输入，执行器将其放到实测外端面。盲孔以 `high-low` 为深度、起点跟随端面，贯穿孔使用 SW 原生贯穿终止。无这些字段时保留旧基准面与偏移起点行为。斜孔使用 `oblique_cut` 的独立起点和法向。生成计划经过 OCP 重放对照后，仍须做实际 SW 保存重开、驱动尺寸试改与恢复。自动计划不覆盖锥段和倒扣。

## 验收

辅助脚本 [solidworks-part.ps1](../scripts/solidworks/solidworks-part.ps1) 需由 Windows PowerShell 5.1 的 STA 模式执行。`--plan` 使用 `RebuildValidate`，在同一 SolidWorks 连接里保存、关闭并重开候选，再使用和 `Validate` 相同的验收流程。验收要求单一有效实体、完全定义且有驱动尺寸的草图和关联特征，检测剩余导入主体，并做几何基线的双向实体差。`Audit` 可单独列出尺寸名、草图和实体信息。临时改动可以指定 `--edit-dimension 'D1@草图名'`，默认尝试代表性驱动尺寸，通过双向实体布尔差检查形状变化（移动孔位即使总体积不变也可通过），并回读尺寸及恢复后的几何，按配置体积容差确认恢复原值。关键孔径、曲面和设计参数还应按用户要求单独核对。预览默认写到原生工作目录，可用 `-NoPreview` 跳过截图。

默认包围盒允许差 0.001 mm，体积及双向布尔差容差 0.01 mm³。先按源 STL 精度、真实几何变化及用户需求判断是否调整，记录依据。适用情况下核对最终孔轴、直径、深度、圆角半径和连接。单件回读通过后交付最终 SLDPRT；多组件任务还需按原件核对实例、装配位置和整体几何，重开最终 SLDASM 验证引用完整后连同配套零件交付。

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
