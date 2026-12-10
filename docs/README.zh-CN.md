<p align="center"><img src="../assets/branding/banner.zh-CN.svg" width="100%" alt="PrismSwitch"></p>

<h1 align="center">PrismSwitch</h1>
<p align="center"><strong>双输入，一块屏幕。</strong><br>在 Linux 下让兼容的老款 iMac 重获新生，成为 DisplayPort 显示器。</p>
<p align="center"><a href="../README.md">English</a> · <a href="README.fr.md">Français</a> · <a href="README.zh-CN.md">简体中文</a></p>

## 功能

- 在 iMac 内置显卡和外部 Mini DisplayPort 信号源之间进行硬件切换，无需远程桌面串流。
- 通过 keyd 自定义快捷键；在已验证的系统上，锁屏和登录界面也可使用。
- 可恢复的多种节能配置：CPU 频率上限、Turbo 控制、选择性暂停用户服务，以及可选的内部 DPMS 熄屏。
- 图形设置和终端配置向导、SSH 恢复命令、串行化 SMC 访问、状态读回和回滚。
- 原生 Rust 控制器，保留上游 C SMC 工具。图形设置界面可选，需 Python/Tk；启动管理工具使用 Python 3。
- 无需云账户、网络服务、遥测或持续轮询。

## 兼容性与验证

| 机型 | 状态 |
|---|---|
| iMac11,1（2009 年末 27 英寸） | 旧部署已实机确认 2560 × 1440、约 60 Hz 正常显示。Rust 控制器已部署并通过双向 SMC 路由、keyd M/E 快捷键、CPU/DPMS 恢复和风扇自动控制的实机验证；新的视觉与音频确认仍待完成。 |
| iMac11,3（2010 年中 27 英寸） | 上游原始方法曾验证；新控制器为实验支持，需明确启用。 |
| iMac10,1 | 实验支持，仅允许检测到原生 2560 × 1440 面板的设备。 |
| 2011–2014 年 Thunderbolt TDM、21.5 英寸、Retina 及更新机型 | 本控制器不支持。 |

需要 Linux x86-64、systemd、applesmc 的 SMC 键索引 sysfs 接口、Rust 1.85+（仅构建时）、GCC 和兼容的原生 DP 信号源及线缆。KDE Wayland 的 DPMS 需要 kscreen-doctor，X11 需要 xset。请保留 SSH 连接以便恢复。接口形状相同不代表硬件兼容。

**0.5.3 开发预览版：** 已在一台参考 iMac11,1 上验证硬件路由、RAM 启动及返回已安装系统。更新后的控制器和 Python 测试在 Debian 13、Fedora 43 和 Arch Linux 中通过，但不代表所有发行版的原生启动均已验证。实体电源键操作与插座功耗实测仍待确认。参见 [Instant Monitor 与验证矩阵](INSTANT_MONITOR.md)。

## 安装

安装 Rust/Cargo、GCC、systemd 工具和 util-linux。快捷键需要 [keyd](https://github.com/rvaiya/keyd)（Arch/CachyOS 的 extra 软件仓库提供）。

```sh
git clone https://github.com/GodsQuantum/PrismSwitch.git
cd PrismSwitch
./install.sh
sudo prismswitch configure
```

构建过程使用普通用户权限，生成原生二进制文件和 SHA-256 校验记录。已有构建可使用 sudo ./install.sh --prebuilt。安装程序不会自动切换屏幕、安装系统软件包或覆盖现有配置。在已通过验证且安装了 keyd 的 iMac 上，会自动应用已保存的快捷键（全新安装默认 M/E/U）并启用开机服务。其他 keyd 配置不会被覆盖；请使用 configure --no-hotkeys，手动合并 prismswitch keyd-config 输出的绑定。

无需在 iMac 上安装 Rust：从同一提交的成功 [Linux 检查](https://github.com/GodsQuantum/PrismSwitch/actions) 下载 **prismswitch-linux-x86_64** 构建产物，将四个文件解压到该仓库的 `target/release/`，再运行 `sudo ./install.sh --prebuilt`。构建使用 Ubuntu 24.04，需要兼容的 x86-64 glibc。安装程序验证构建记录和 SHA-256 校验值。

## 图形设置

从应用程序菜单打开 **PrismSwitch 设置**，或以普通用户身份运行 `prismswitch-settings`。可选图形界面需要 Python 3 和 Tkinter（Debian/Ubuntu：`python3-tk`，Fedora：`python3-tkinter`，Arch：`tk`）、pkexec 以及桌面授权代理。仅在读取或应用特权设置时请求管理员授权。全局快捷键需要 keyd。

![PrismSwitch 图形设置：快捷键与启动选项](settings-screenshot.zh-CN.png)

*真实应用程序截图，使用演示配置；未修改任何设备设置。*

- **不勾选电源键模式：** 正常启动 Linux，Ultra Eco 快捷键不可用。
- **勾选电源键，不勾选 RAM：** 从磁盘运行最小 Linux，显示外部画面；再次按电源键进入桌面，无需重启。
- **两项均勾选：** 正常关机后从内存启动显示器，使用显示器期间不挂载 Linux 磁盘；再次按电源键进入 Linux。U 即使在锁屏时也会直接重启进入此模式。若 RAM 不可用，则使用当前磁盘显示器模式。

可以独立修改或禁用每个快捷键，包括自定义节能配置。在已通过验证的 Limine 安装中，可选择默认的电源键显示器流程，以及 Linux 正常关机后是否优先选择 Ultra Eco RAM。禁用该流程将恢复正常 Linux 启动，保留手动恢复入口。启动设置在下次启动时生效；保存设置不会重启电脑。图形界面不会安装未经验证的启动集成。终端向导仍然可用。

## 在 iMac 上完成一次性设置

![声音和设备设置](peripherals-screenshot.zh-CN.png)

1. 连接 DisplayPort，并让两台电脑处于同一个可信局域网。只在 iMac 安装 PrismSwitch。共享外设要求两台电脑的 SSH 服务正常运行；图像和声音不需要 SSH。
2. 打开 **声音和设备**，选择扬声器、麦克风和摄像头。输入源电脑的 SSH 用户名及地址，例如 `alex@192.0.2.10`。输入 IPv4 地址时，程序会根据本机路由建议 iMac 的返回地址。
3. 首次配对选择 **授权并准备**。在 iMac 终端中完成原生 OpenSSH 提示、主机指纹验证及所需的管理员授权。经确认后仅安装支持的发行版中缺少的原生工具，并仅授权已安装的 iSight 命令，不授予通用免密码 sudo。PrismSwitch 不传输或存储密码与私钥。
4. 选择 **检查并配对**。iMac 通过 SSH 部署现有脚本和 systemd 用户服务，无需第二个图形程序、完整应用或互联网服务。显示器模式下麦克风和摄像头自动连接，返回电脑模式时断开，不强制修改默认设备。
5. 在已验证的启动后端上，通过 **启动和快捷键** 选择电源键及 RAM。新的未验证启动集成仍需准备，程序不会自动修改未知引导配置。

如果源电脑没有运行 SSH 服务，必须在该电脑上启用一次（或通过其他已授权的管理方式）。之后可在 iMac 上完成全部配对操作，包括远程管理员提示。参阅[外设共享指南](PERIPHERALS.md)。

## 快捷键

| 快捷键 | 功能 |
|---|---|
| Ctrl+Alt+M | 普通输入切换，先恢复任何已启用的节能配置。 |
| Ctrl+Alt+E | 启用外部输入节能模式；再次按下恢复内置输入及原始设置。 |
| Ctrl+Alt+U | 直接重启进入已验证的 Ultra Eco RAM，无需确认。 |

Eco 保留已安装的操作系统和正在运行的应用。Ultra Eco RAM 是独立启动模式，不是更强的实时节能配置：请先保存工作，再正常重启。已验证的系统会在正常关机时选择下一次 RAM 启动。默认 U 操作为 `ultra-eco`；RAM 后端未经验证时拒绝重启或修改固件。三个默认快捷键均可自定义或禁用，更新保留用户选择。U 通过 systemd-logind 请求正常的硬件重启，在锁屏或登录界面也可使用，不解锁会话，也无需确认。遵守关机抑制锁。请先保存工作；正常重启不能保证未保存文档不丢失。无需 KDE/GNOME。Instant Monitor 模式下，按 iMac 电源键请求返回已安装的桌面。M/E 快捷键适用于运行中的桌面，而非 RAM 环境。参阅[验证矩阵](INSTANT_MONITOR.md)。

快捷键必须由 **iMac** 接收，而不是外部信号源电脑。配置向导允许添加多个命名配置并设置快捷键。CPU 百分比基于原有允许频率范围：0 表示最低频率，100 表示原有上限。状态暂存在 /run，仅暂停明确指定的非 root 用户服务。节能模式启用期间会阻止系统休眠。

参阅[配置示例](../assets/config.example.json)和[技术指南](TECHNICAL.md)。

## 命令（使用 sudo）

| 命令 | 功能 |
|---|---|
| prismswitch on / off / toggle | 外部 / 内部输入 / 普通切换 |
| prismswitch profile eco | 切换命名节能配置 |
| prismswitch status | 读取 SMC 路由请求及配置状态 |
| prismswitch kick | 切回内部，等待三秒，再切换外部 |
| prismswitch restore | 恢复电源设置，不改变输入 |
| prismswitch ultra-eco | 直接重启进入已验证 RAM（遵守抑制锁） |
| prismswitch configure | 交互式配置 |
| prismswitch hotkeys-install | 应用已保存并验证的快捷键 |
| prismswitch validate | 验证配置 |
| prismswitch keyd-config | 输出生成的快捷键配置 |

### 可选 DisplayPort 音频转发（iMac11,1）

安装 `alsa-utils`。全新安装检测到经过验证的编解码器和 ALSA 工具时自动启用转发；可在 **声音和设备** 中修改。PrismSwitch 自动识别 CS4206，通过原生 `alsaloop` 和临时非特权 systemd 服务在外部显示模式（普通和节能）转发音频，返回内部显示时停止并恢复原 IEC958 采集开关。`sudo prismswitch audio-sync` 不切换屏幕即可同步音频状态。`status` 验证设备状态，不代表扬声器实际发声。

已测试的音频格式为 48 kHz 双声道 PCM。信号源应选择 iMac 的 HDMI/DP 音频输出。WirePlumber 0.5 下可参考[英文说明](../README.md#optional-displayport-audio-relay-imac111)的 `Color LCD` 专用规则即使没有播放也保持 PCM 时钟，避免空闲噪声。断线、信号源重启、其他采样率和机型仍需验证。更新保留已保存的音频偏好。

卸载：sudo ./uninstall.sh。保留系统软件包、其他 keyd 设置、当前输入和 PrismSwitch 配置。

## 开发

[macOS 与 Windows 可行性](PLATFORMS.md) · [更新日志](../CHANGELOG.md)。`src/` 包含控制器，`tools/` 包含工具和测试，`assets/` 包含资源，`docs/` 包含文档。历史上游工具位于 `tools/legacy/`。

运行 cargo test --locked 与 shellcheck build.sh install.sh uninstall.sh。自动化测试与实际硬件验证分开。

[技术指南](TECHNICAL.md) · [品牌素材](../assets/branding/PRESSKIT.md) · [上游 README](UPSTREAM_README.md) · [许可证与致谢](../NOTICE.md)

本项目是 floe/smc_util 的独立分支。新控制器采用 GPL-2.0-only，原有文件保留各自许可证。与 Apple 无隶属关系，亦不代表上游认可。

## 音频与外设 (0.4.0)

iMac11,1 可选用四声道 ALSA 音频校正（`alsa-utils`、`swh-plugins`）；在配置向导中启用 `audio_passthrough` 和 `audio_dsp`。不可用时回退至立体声。实际声学效果仍待验证。通过 SSH 按需共享摄像头及麦克风，参见 [Peripheral sharing](PERIPHERALS.md)。安装不会自动共享外设。

在经过验证的 iMac11,1 / CS4206 上，`sudo prismswitch-local-audio --enable` 可添加使用同一 DSP 的原生 PipeWire/WirePlumber ACP 扬声器配置（立体声输入、四声道硬件输出、48 kHz）。在没有播放音频时重新加载 WirePlumber，或重新登录。保留原生耳机与麦克风配置，并尊重已保存的选择。`sudo prismswitch-local-audio --disable` 可禁用，随后重新加载。无需新增服务，更新时自动刷新受管理的配置。切换到 DisplayPort 时应避免本地音频同时占用设备；耳机实际插拔及声学校准仍需验证。

**命令行配对：** 完成图形化授权准备后，在 iMac 上运行 `prismswitch-pair-source SOURCE_SSH_ALIAS IMAC_SSH_ALIAS`，向受信任的 Linux 信号源安装客户端。摄像头和麦克风随外部显示模式连接或断开，不强制更改默认设备。可用 `--no-camera` 或 `--no-mic` 禁用。参见 [外设文档](PERIPHERALS.md)。
