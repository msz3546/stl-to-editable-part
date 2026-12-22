---
name: stl-to-editable-part
description: Rebuild STL or 3MF meshes as editable native SolidWorks SLDPRT parts with fully defined sketches and driving dimensions. Use for STL/3MF 转可编辑零件、网格转 SLDPRT or parameterizing a supplied mesh. For STL to STEP alone or STEP-only input use the corresponding separate skill.
---

# STL 转可编辑 SolidWorks 零件

从 STL 或提取后的单件网格交付可编辑的 `.SLDPRT`。大平面应能整面选取，能可靠恢复的孔和圆角应使用解析几何。以原生拉伸、切除、孔等特征驱动形体，并以可修改的尺寸和几何关系完全定义建模草图。

建模前估算并在构建中审核尺寸数量：单张草图或整件的唯一尺寸总数**超过 100**，先复核必要性，避免为“完全定义”逐点堆坐标尺寸。比较母特征＋阵列、几何关系、较少曲线和必要截面；确需保留时记录理由及替代方案。最终计数超限时，脚本保留候选及复核模板。按 [复核后续接](references/workflow.md#复核后续接) 完成技术检查并用 `-ResumeReview` 续接，无需额外用户确认。规划原则详见 [密集尺寸数量审核](references/native-reconstruction-performance.md#密集尺寸数量审核)。

重建以用户原件及其明确要求的修改为准，先读 [原件一致性与装配交付](references/source-consistency.md)。保留组件实例、单位、几何与位置；原件有明确装配布局且用户未限定只要散件时，交付对应 `.SLDASM` 及配套零件。单件验收不能替代装配一致性检查；未恢复的组成、位置或几何必须明确说明。

按几何证据选择原生建模方法。等厚开口盒、十二边等半径圆角实心盒、双截面三次样条放样可用 `-FitEnvelope auto` 检查唯一匹配，或用 `plan_envelope.py` 单独检查拟合。详见[抽壳、交汇圆角、放样及斜孔](references/native-surfaces.md)。轴对齐盒体上的主轴孔、斜向平底盲孔和斜通孔先按 [孔壁与原生切除计划](references/csg-native.md) 复核 CSG 几何。锥段、变半径、挂钩、筋条及复杂混合外形按原件逐区建模，禁止删除无法解释的特征来匹配模板。

对于带挂口、变截面和竖筋的单件，按[组合件截面分析](references/compound-sections.md)用 `analyze_compound.py` 复核薄壁、净空、阵列和截面高度。保留转角剩余区，分步检查外壁、母筋合并、阵列、内腔和开口。分析报告不得用作原生零件验收记录。

孔壁区域识别、盲孔/台阶/斜孔候选和双向采样验证见 [区域识别与交付门禁](references/region-reconstruction.md)。新识别结果是原生特征计划的测量依据，不能据此声称已自动生成相应 SW 特征。当前 `convert_part.py` 准备阶段继续生成明确标记的分面工作基线；最终原生零件另按本技能验收，复杂曲面还需与源网格做双向采样及连接连续性检查。

3MF 输入先解析单位、组件引用与实例变换，分清打印摆放和装配位置，记录目标坐标与变换；现有转换入口接收提取后的单件 STL，不直接把 3MF 当 STL 传入。数字、刻字和大批轮廓先按 [文字与批量重建](references/native-reconstruction-performance.md) 选择文字或连续曲线，避免把网格碎线全部变成独立尺寸。

SolidWorks 原生控制优先复用已验证的 64 位隔离 Python 环境及 `pywin32` / `comtypes`，在能访问实际 CAD 实例的 Windows 交互会话运行。先按 [Python COM 控制](references/python-com-control.md) 检查环境和连接，再执行建模；现有计划可继续用本技能的 PowerShell/C# 重建与验收。网格阶段的 NumPy/OCP 依赖单独核对。

1. 确认输入、单位、左右件和交付位置，保存源哈希、组件/实例清单和坐标变换，分清原始装配与打印摆放。按毫米推定时，在交付中说明。每件使用单独的工作目录，总装保留各件对应关系，续接同一任务时复用它。
2. 重出同一份已验收零件时，用 `-ReuseVerified` 传入原任务的 `verified-result.json`，见 [复用已验收结果](references/workflow.md#复用已验收结果)。`-FitEnvelope` 自动准备光滑基线和原生计划。已有抽壳、斜孔、整件圆角或放样计划时同时传入 `-Plan`、`-VerifiedGeometryStep`、`-VerifiedGeometryReport`。其他新件可从 `-PrepareOnly` 开始，按 [原生特征计划](references/workflow.md#原生特征计划) 和 [光滑曲面验证](references/smooth-surfaces.md) 测量几何，再创建 SolidWorks 原生特征。

   ```powershell
   & '<技能目录>\scripts\run-on-windows.ps1' -Source '.\零件.stl' -WorkDir '.\work\零件' -Units mm -PrepareOnly
   # 实测并写好 plan.json 后运行
   & '<技能目录>\scripts\run-on-windows.ps1' -Source '.\零件.stl' -Destination '.\零件-可编辑.SLDPRT' -WorkDir '.\work\零件' -Units mm -Plan '.\work\零件\plan.json'
   ```

3. 在 Windows 上从技能加载结果获取入口绝对路径。按方案建模时，脚本在同一 SolidWorks 连接里重建和验收。仅在环境尚未确认或依赖报错时用 `-Check`，见 [依赖配置](references/deepseek-harness.md)。失败后按阶段日志从已有几何基线继续。缺少可辨识的圆角边时，先根据端点、曲线类型和邻面定位，再提交选边。
4. 新建的候选保存后重开并强制重建。检查实体、轮廓、关键孔位与圆角、草图完全定义、驱动尺寸及下游特征。试改代表性尺寸，确认形体变化后恢复。脚本已有验收日志时，直接引用结果。多版候选先核对有变化的区域，对最终候选执行完整几何比对，并按原件清单核对组件实例和装配位置。已有通过结果且候选和基线哈希相同，仅在原验收覆盖本次交付范围时沿用。交付核验后的零件及适用的总装依赖，说明尺寸假设、公差和任何未恢复的内容。

脚本适用于 Windows 上的本机 SolidWorks。普通网格管线支持二进制或 ASCII 的单个闭合定向流形。默认测量基线使用旧版 `paired` 引擎，自动圆柱恢复覆盖两张平行面之间、同一组轴向且两端可匹配的直通孔，支持 X/Y/Z 和斜轴。探测圆角时可按 [快速定位](references/smooth-surfaces.md#快速定位) 复用带源文件、参数及算法指纹的缓存。完整建模须核对真实特征类型、尺寸驱动及试改恢复后的几何。

在 DeepSeek Harness 中使用本机工作区。把中间文件和输出放在会话允许写入的目录。若 shell 权限阻止启动 CAD 或读取文件，遵循 Harness 的授权流程。Python 与 OCP 的检查方法见 [DeepSeek Harness 运行方式](references/deepseek-harness.md)。
