# 保留原字形的平滑刻字

用于字体未知、需要保留网格数字外形，并且侧壁应为连续曲面的重建任务。现有 `plan.json` 拉伸入口只接受折线与圆；本页记录独立原生 API 路线，不表示该入口已支持自动样条拟合。

## 轮廓与曲面

先把每个字形的外环和字腔归为同一组，区分真实尖角、直线边和采样形成的折角。对平滑部分拟合三次 Bézier 段，在相接处保持切向连续；保留真实尖角，不把数字 0 强制改为圆。可将相接的光滑段合为 G1 B 样条，减少原生实体数。拟合后检查闭合、自交、字腔数量、笔画宽度、位置和双向轮廓偏差。

拟合容差取决于输入精度与用户需求。对拟合曲线密集采样后算出的距离，应明确写作轮廓采样偏差；不能当作经过认证的完整三维 Hausdorff 界或原设计公差。字体匹配不足时保留轮廓路线，不静默替换成相似字体。

SolidWorks 的 `CreateSpline2(PointData, SimulateNaturalEnds)` 第二个参数控制端部模拟，不是闭合开关。创建闭环后仍要核对真实闭合与切向状态。

## Python COM 参数对象

实测的显式 B 样条路线是 `CreateSplineParamData()` → 设置阶数、控制点与节点 → `CreateSplinesByEqnParams2()`。三次曲线的 `Order` 为 4。单段 Bézier 使用 4 个控制点与 `[0,0,0,0,1,1,1,1]` 节点；组合光滑段时须同步控制点和节点重数，检查接口实际返回的曲线数量。

在 SolidWorks 2025 SP5 中，`ISplineParamData` 对象可能缺少可用的 `GetTypeInfo()`。晚绑定会把带参数的设置方法读成布尔值，`CastTo()` 也可能失败。若该 SolidWorks 类型库已通过当前安装的类型库生成器加载，可使用现有生成类：

```python
from win32com.client import gencache, VARIANT
import pythoncom

factory = getattr(sketch_manager, "CreateSplineParamData")
raw = factory if getattr(factory, "_oleobj_", None) is not None else factory()
cls = gencache.GetClassForCLSID("{8756D54C-F73E-4FC4-A3F7-1588BAFB35B7}")
if cls is None:
    raise RuntimeError("先加载当前 SolidWorks 安装的类型库，或改用强类型 C# 路线")
data = cls(raw._oleobj_)
data.Dimension = 3
data.Order = 4
data.Periodic = 0
data.ControlPointsCount = 4
points = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [
    0.003, 0.003, 0.0, 0.003, 0.009, 0.0,
    0.009, 0.009, 0.0, 0.009, 0.003, 0.0,
])
knots = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8,
                [0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0, 1.0])
if not data.SetControlPoints(points) or not data.SetKnotPoints(knots):
    raise RuntimeError("样条参数设置失败")
created = sketch_manager.CreateSplinesByEqnParams2(data)
if created is None:
    raise RuntimeError("样条创建失败")
```

传入生成类的是 `raw._oleobj_`，不是 Python 包装对象。不要清理 COM 缓存、改注册表或假定某个机器的生成文件路径与类型库版本。该示例只创建一段曲线；完整闭环、关系、尺寸和实体切除仍按任务验证。

## 定义、替换与保存

批量创建几何后恢复求解和图形设置，再完全定义。对实测轮廓关闭自动 Equal/Parallel/Tangent 推断，防止移动近似点；剩余自由点用实际坐标尺寸或与原点水平/垂直关系补齐。API 返回成功不足以证明完全定义，必须回读状态、真实驱动尺寸、Fix 和有效消费特征。

替换已有刻字时，在工作副本上先记录旧特征及其消费的草图。删除选项 `swDelete_Absorbed=2`，`swDelete_Children=1`，不能互换。删除后核对是否遗留未消费草图；只清理确认属于本次替换、没有有效消费者的旧草图。不要把旧折线隐藏后当作已经重建。

保存重开后试改代表性字形尺寸，确认闭环仍可生成有效实体，再读回尺寸并恢复原形状。主体参数也按任务要求验证。只在构建阶段完全定义、最后不重开复核，会漏掉孤立草图和重建后状态变化。

## 样条体积测量差异

SolidWorks 2025 SP5 的闭合多跨度样条案例中，文档质量属性与实际导出曲面的积分出现差异；请求最高质量属性精度也未消除该差异。独立 OCCT 参考保留单个多项式跨度时，体积积分更稳定；闭合多节点 p-curve 需额外核查。这个观察不适用于所有样条、版本或测量 API。

遇到类似差异时，保留默认验收失败，先检查单位、有效实体、闭合字腔、真实几何变化与测量方法。对实际原生零件导出的 STEP 和独立参考做自适应曲面积分，记录导出/参考/候选哈希、积分精度及原容差。布尔运算产物无效或返回异常时不能当作实体相同。

若任务采用另行记录的验收路线，应明确说明用独立积分核对体积，并继续执行原生边界、双向实体差、全部草图、驱动尺寸读回和恢复检查。仅隐藏边线、放宽阈值、删除体积门禁或更换基线后沿用旧通过记录，都不能解决问题。本技能的通用验收器仍保留原体积、边界和布尔差门禁；本次未把任务专用的测量替代固化为默认行为。

## 验证范围

2026-12-08 在 SolidWorks 2025 SP5（33.5.0）上验证了显式三次样条创建、闭合字腔、完全定义、保存重开、原生切除及尺寸修改/恢复。独立闭合字形通过未修改的原生验收器；密集刻字案例采用另行记录的高精度体积路线，原生实体差和尺寸恢复仍按原容差检查。未验证通用字体恢复、任意网格自动拟合或其他 SolidWorks 版本，未将案例 CAD 或原始日志加入仓库。
