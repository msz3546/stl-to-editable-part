# STL 转可编辑 SolidWorks 零件

DeepSeek Harness 插件 `dsh-stl-to-editable-part`。它在左侧栏增加一个立方体入口，打开「STL 转可编辑零件」工作台；同时注册 `/stl-to-editable-part` 技能。安装后，工作台可以收集 STL 路径、单位和输出文件名，并在新会话中填入转换任务。

v0.4.0 增加孔壁区域识别、几何偏差检查和尺寸数量审核。工作台生成任务，实际重建与验收在本机完成。

| 环节 | 范围和限制 |
| --- | --- |
| [孔壁和曲面](skills/stl-to-editable-part/references/region-reconstruction.md) | 从孔壁、开口和邻面判断平底盲孔、台阶孔及斜孔。光滑 STEP 需覆盖全部源三角面，核对可能被误标为平面的区域，并双向采样。 |
| [原生特征](skills/stl-to-editable-part/references/csg-native.md) | 凸平面包络可试验性重建部分钻尖、沉头和相交孔。自动原生计划仅覆盖轴对齐盒体和主轴圆柱孔。斜孔、锥段及复杂曲面仍需专门建模。 |
| [验收与续接](skills/stl-to-editable-part/references/workflow.md) | 单草图或整件超过 100 个唯一尺寸时暂存候选。复核后用 `-ResumeReview` 续接。复用须保留新版验收记录、原生日志和零件。旧版验收记录缺少计数，需重新验证。 |

## 使用

1. 在 DeepSeek Harness 安装插件后，点击左侧栏的立方体图标，打开转换工作台。
2. 填写 STL 文件路径，选择单位；输出文件名可留空。
3. 点击「打开转换会话」。插件会打开当前或最近工作区的新会话，并把完整任务填入输入框；检查后发送。
4. 也可以直接在对话中输入 `/stl-to-editable-part`，给出 STL 文件、单位和目标文件名。

工作台还提供「复制提示词」，便于在已有会话中使用。

## 安装

在 DeepSeek Harness 桌面版打开「插件管理器」，选择「添加插件」，填入 `.tgz` 的下载地址或下载后的绝对路径。启用插件后即可使用侧栏入口。若界面提示需要重启，请重启 Harness。 [查看安装包](https://github.com/msz3546/stl-to-editable-part/releases)

有 CLI 的用户也可以在目标 profile 安装。将命令中的 profile 和文件路径换成自己的值。

```powershell
dsh plugin --profile desktop add 'file:C:/Downloads/dsh-stl-to-editable-part-0.4.0.tgz'
```

## 运行环境

- Windows x64
- 本机可运行的 SolidWorks
- Python 3.12 x64、NumPy、Open CASCADE Python 绑定（OCP）

依赖检查与安装见 [`skills/stl-to-editable-part/references/deepseek-harness.md`](skills/stl-to-editable-part/references/deepseek-harness.md)。安装插件本身不需要启动 CAD。

STL 没有单位。按毫米推定时，应在交付说明中写明。自动管线适合单个闭合、定向流形网格。`-PrepareOnly` 生成测量用工作基线，可能保留分面。需要光滑基线时先运行区域分析、重建及双向采样，再将 STEP 和报告一并传给原生构建入口。采样最大偏差不能证明全表面误差上界。

3MF 任务先按技能流程解析单位、组件和实例变换，再提取单件 STL；工作台及现有转换入口仍接收 STL。数字和刻字的平滑侧壁采用原生文字或连续曲线路线，见[文字与批量重建](skills/stl-to-editable-part/references/native-reconstruction-performance.md)及[保留原字形的样条重建](skills/stl-to-editable-part/references/native-smooth-lettering.md)。后者记录 SolidWorks 2025 SP5 的实测方法与适用限制，当前 JSON 拉伸计划尚未实现任意字形的自动样条拟合。

## 包结构

| 文件 | 作用 |
| --- | --- |
| `index.js` | Host 入口，注册技能 |
| `client.js` | Web Client 入口，注册左侧栏图标和主面板 |
| `cordis.patch.yml` | Bundle 补丁 |
| `locale/` | 插件管理器的标题和描述 |
| `assets/icon.svg` | 插件图标 |
| `skills/stl-to-editable-part/` | 技能说明、脚本和参考文档 |

## English

`dsh-stl-to-editable-part` adds a cube entry to the left sidebar and a conversion workbench. Enter an STL path and units, then open a new session with the conversion prompt drafted. The plugin also registers the `/stl-to-editable-part` skill.

Conversion runs locally on Windows x64 and requires SolidWorks, Python 3.12 x64, NumPy, and OCP. The mesh pipeline targets one closed, oriented manifold. The pilot STEP engines handle selected blind, stepped, oblique and intersecting holes. Automatic native plans cover axis-aligned boxes with principal-axis cylindrical cuts. Smooth baselines require reviewed regions and two-way sampling. More than 100 unique dimensions in a sketch or part trigger a necessity review. Use `-ResumeReview` after documenting the decision. Legacy receipts require revalidation.
