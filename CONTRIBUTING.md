# 贡献与回归验证

提交问题时，请提供项目版本、运行阶段、最小复现命令、预期与实际结果。
几何问题请附可公开的最小模型或生成脚本，并明确 STL 单位。不要上传有保密要求的 CAD、个人路径、账户凭据或完整会话日志。

修复请通过 Fork 分支提交 Pull Request，说明根因、行为变化、回归测试和验证边界。
普通功能缺陷可公开报告；疑似可利用的安全漏洞请先使用仓库 Security 页面提供的私密报告渠道（若启用），避免在公开 Issue 放入攻击细节。

## 无 SolidWorks 的自动测试

在 Windows、Python 3.12 x64 和 Node.js 22+ 下运行：

```powershell
python -m pip install --only-binary=:all: numpy==2.3.5 cadquery-ocp-novtk==7.9.3.1.1
python -m unittest discover -s tests -p "test_*.py" -v
node --test tests/test_client.mjs
```

这些测试覆盖输入解析、几何预处理、工作目录续接、发布保护和工作台交互。
Native 测试使用 API 替身时，只验证控制流程，不代表 SolidWorks 建模实机验收。
CI 使用相同的 Windows 环境运行回归。

## SolidWorks 验收

涉及原生 CAD API 的修改，还应在有许可的 SolidWorks 环境验证：重建、保存、重开、单实体有效性、草图完全定义、尺寸驱动以及恢复原几何。
改变孔位置时，即使总体积和包围盒不变，也应检测到实际形状变化。
请在 PR 中列出实际 SolidWorks 版本、模型类型、测试尺寸和未验证部分。
