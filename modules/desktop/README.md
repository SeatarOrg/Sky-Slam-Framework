# 追光桌面端

双击 [Zhuiguang.sln](Zhuiguang.sln) 在 Visual Studio 中打开解决方案。唯一的启动项目是 [Zhuiguang.csproj](Zhuiguang.csproj)，使用 C#、WPF 和 .NET Framework 4.8。

## 在 VS 中调试

1. 在 Visual Studio Installer 中确认已安装「.NET 桌面开发」和 .NET Framework 4.8 目标包。编译界面无需启动 Python。
2. 保持本仓库的目录结构。运行时追光会向上查找 `tools/ui_api.py`，并在框架根目录通过 Conda 启动 `sky-capture` 环境。确保启动 VS 的环境能在 cmd 中运行 `conda`。
3. 选择 **Debug | Any CPU**，按 **F5** 启动调试。项目沿用 [应用清单](Properties/app.manifest) 的管理员权限要求。如果 VS 提示需要提升权限，选择以管理员身份重新启动。按 **Ctrl+F5** 可直接运行。
4. 主窗口显示「准备就绪」表示已连上框架。仅调试连接无需打开游戏。关闭主窗口会请求框架正常退出。

| 调试目标 | 断点位置 |
| --- | --- |
| 框架启动、请求和响应 | [FrameworkClient.cs](Services/FrameworkClient.cs) 中的 `Start`、`Send` 和 `Receive` |
| 能力协商、会话与事件分发 | [SessionService.cs](Services/SessionService.cs) 中的 `Receive`、`Start` 和 `StartTask` |
| 首页操作与状态提示 | [HomeViewModel.cs](ViewModels/HomeViewModel.cs) 中的 `Toggle`、`OnStateChanged` 和 `OnRequestFailed` |
| 点云、检测框和悬浮窗 | [OverlayController.cs](Rendering/OverlayController.cs) 中的 `Hloc`、`Yolo` 和 `Geometry` |

Debug 构建会把框架的标准错误流写入 VS「输出 → 调试」。如果连接后立即退出，可在仓库根目录按[框架说明](../../README.md)单独启动 JSON 服务，检查 Conda 环境。F5 调试的是 C# 客户端，Python 服务在独立进程运行。

## 编译与验证

在仓库根目录运行下列命令。脚本通过 `vswhere` 或 PATH 查找 MSBuild，构建与 VS 相同的解决方案。

| 配置 | 命令 | 相对本目录的输出 |
| --- | --- | --- |
| Debug | `.\modules\desktop\build.cmd Debug` | `bin\Debug\追光.exe` 和 `追光.pdb`，关闭优化 |
| Release | `.\modules\desktop\build.cmd` 或追加 `Release` | `dist\追光.exe`，开启优化，无 PDB |

在 VS 开发者命令提示符中可运行[交互测试](../../tests/desktop/DesktopTests.cs)。独立测试项目使用模拟框架驱动真实 WPF 控件，检查页面切换、选图、选窗、任务命令、Esc、重连和旧版渲染回退。无需 Conda、游戏或地图文件。

```bat
msbuild tests\desktop\Zhuiguang.Tests.csproj /t:Test /p:Configuration=Debug
```

在 Windows PowerShell 中运行[离屏测试](../../tests/desktop_render.ps1)。测试读取 `map/yu_jing/fused.ply`，检查调试配置、界面资源和悬浮窗。加上 `-CheckTransport` 会启动真实 JSON 服务，验证握手、订阅及地图资源，期间不会启动游戏采集或导航。

```powershell
powershell.exe -NoProfile -STA -File .\tests\desktop_render.ps1 -Configuration Debug -CheckTransport
powershell.exe -NoProfile -STA -File .\tests\desktop_render.ps1 -Configuration Release -CheckTransport
```

## 项目结构

| 路径 | 用途 |
| --- | --- |
| [App.xaml](App.xaml) | 启动窗口和全局资源字典 |
| [Views](Views/) | [Shell.xaml](Views/Shell.xaml) 管理窗口、公共标题栏、返回按钮和切页动效，四个页面各自定义布局与局部交互 |
| [ViewModels](ViewModels/) | Shell 管理页面和 Esc，Home 管理会话操作，Maps、Settings 和 History 分别管理选图、设置和记录 |
| [Models](Models/) | 地图、采集窗口和历史记录的数据对象 |
| [Themes](Themes/) 和 [Assets](Assets/) | 控件样式、颜色、Logo 和图标 |
| [Services](Services/) | 框架进程、UTF-8 JSON Lines 收发、会话和事件分发 |
| [Rendering](Rendering/) | 本地点云读取、点云和检测框绘制、悬浮窗口布局 |
| [Interop](Interop/) | Windows 作业对象、亚克力和圆角效果 |
| [Properties](Properties/) | 程序集信息、权限和 DPI 清单 |

## 自定义界面

[ShellViewModel](ViewModels/ShellViewModel.cs) 是窗口的 DataContext。[首页](Views/HomeView.xaml)、[地图](Views/MapView.xaml)、[预览记录](Views/HistoryView.xaml) 和 [设置](Views/SettingsView.xaml) 都是独立的 `UserControl`，继承窗口的 DataContext，共用 [Styles.xaml](Themes/Styles.xaml) 中的资源。Shell 通过 `Visibility` 切换页面，保留各页状态。首页的模式切换和按钮动效由 `HomeView` 处理，新增记录时由 `HistoryView` 滚动到顶部。按钮可用性由命令的 `CanExecute` 控制。

`SessionService` 负责封装协议。窗口几何、HLoc、YOLO 和悬浮日志事件直接转交 `OverlayController`，避免逐帧更新绑定集合。只修改界面无需更改框架和算法模块。构建仍使用 .NET Framework 4.8 自带组件，测试程序集单独输出。

协议见 [UI API](../../docx/SkyFramework-UI-API-v1.md) 和 [渲染 API](../../docx/SkyFramework-Rendering-API-v1.1.md)。
