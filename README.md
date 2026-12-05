# godot-handheld-etc2

**把 Godot 4 的 Windows 成品包重新压成 ETC2，让 2 GB 内存的 Linux 掌机跑得动**
Recompress a Godot 4 game's lossless textures to ETC2 so it fits a 2 GB handheld.

实机验证：NGP45HT（RK3562，2 GB RAM，Mali-G52 GLES 3.2，1024×768）跑一个
3.62 GB PCK 的 Godot 4.6 游戏（《怀旧服功夫派》）。
标题页进程 RSS 从 **3.25 GB 降到 784 MB**，**60–61 FPS**，资源加载错误 0。

> 本仓库只有工具链，不含任何游戏资源。

## 问题

Godot 4 导出时，`.ctex` 纹理可能是 **PNG 无损**格式（`.ctex` 头 offset 48 的
format = 5）。无损纹理在 PC 上无所谓，在 1–2 GB 内存的掌机上，标题页一预载
2,429 张 1024² 级贴图就 OOM。

Mali-G52 原生支持 ETC2（4–8× 压缩、GPU 直接解码），把纹理重导成 ETC2 后运行内存
约降到 1/4。代价是 PCK 变大（ETC2 是未压缩块数据，PCK 的 zstd 压不动），
但换来的是能跑。

## 结果（实测）

| 指标 | 原包 | 重压后 |
|---|---:|---:|
| 标题页峰值 RSS（PC，headless） | 3.25 GB | 1.04 GB |
| 掌机（2 GB）标题页 RSS | OOM | **784 MB** |
| PCK | 3.62 GB（PNG 无损 `.ctex`） | 22.87 GB（ETC2 块） |
| Wi-Fi 传输用 zstd -19 | — | 1.79 GB（12.8×） |
| 帧率 | — | **60–61 FPS**（GLES3 / Mali-G52） |

## 流水线

输入是 Godot 导出的自包含 exe。PCK 打包在 exe 尾部，切出来：

```sh
# 偏移 = PCK 目录尾标记 GDPC 的 "GDPC" 结束位置往前找；本次为 100699137
tail -c +100699137 Game.exe > /tmp/yierpai.pck
```

1. **`tools/01_extract_png.py`** —— 解析 PCK 目录（u32 条目数 + 每条 path/偏移/size/md5/flags，
   偏移基数 `0x70`），把 format=5（PNG 无损）的 `.ctex` 里的 PNG 负载抽到临时工程。
   需要先导出两个 json：`/tmp/pck_entries.json`（路径,相对偏移,大小）和
   `/tmp/kfp-srcmap.json`（`.godot/imported/*.ctex` → 源资源路径）。
2. **Godot 4.6 重导 ETC2** —— 每 5000 个文件切一个临时工程（硬链接源文件），
   `project.godot` 里设：

   ```ini
   [rendering]
   textures/vram_compression/import_etc2_astc=true

   [importer_defaults]
   texture={"compress/mode":2}
   ```

   单工程 85k 文件导入会卡死（规模超线性），分块后 5 路并行约 5 分钟。
3. **`tools/02_repack_etc2.py`** —— 用生成的 `.etc2.ctex` 按原文件表重建 PCK，
   重算每项 md5、写目录尾 `u64 目录结束位置 + "GDPC"`、修正 header offset 32 的 dir_offset。
4. **传卡** —— `zstd -19` 压缩（1.79 GB），传到掌机解压。SD/exFAT 写入约 5–8 MB/s，
   22.87 GB 解压约 46 分钟。

## 坑（都踩过）

- **并行导入偶发坏文件**：一次导完有 835 个 0 字节/坏头 `.ctex`（Godot 报
  `Compressed texture file is corrupt`）。必须逐个校验尺寸：
  ETC2_RGBA8 = `52 + ceil4(w)*ceil4(h)`，ETC2_RGB8 = 上式 `/2`；坏的串行重导。
- **解压被截断**：zstd 进程结束后文件比预期少 7,788 B，PCK 目录尾部丢失，
  部分脚本/资源加载失败。用**相同绝对偏移**分块 md5 对比确认是干净前缀，
  再从 PC `tail -c +<已写入+1>` 追加缺失尾部，不要重传 22 GB。
- **Weston 必须 root 跑**：ark 身份起 Weston 报 `no drm device found`。
- **Wayland socket 进不去**：Weston runtime 目录是 `0700 root`，降权后的游戏
  报 `Can't connect to a Wayland display`；`chmod 711` 该目录、`chown` socket 后正常。

## 启动集成（NGP45HT / TreeOS）

`tools/launch.py`：复用已有显示会话模式 —— ES 守卫文件
`/run/treeos-flash-play/owns-display`、transient systemd 单元、Weston DRM kiosk
独立 socket、`setpriv` 降权到 `ark`、`pad.py` 把手柄桥成键盘/鼠标（uinput）。
`tools/ports-怀旧服功夫派.sh` 是 ES Ports 入口。

```
/roms/kungfupai/
  yierpai.pck     重压后的 PCK
  godot46         官方 Godot 4.6 arm64
  bindings.json   手柄 → 键码映射
  settings.conf   鼠标速度/死区/连发
  saves/          user:// 存档
```

验证命令：

```sh
sudo -n /usr/local/libexec/treeos-kfp/launch.py --check
sudo -n journalctl -u treeos-kfp-godot -f     # 含 Project FPS
```

## 许可

工具脚本 MIT。`pad.py` 来自作者自己的 TreeOS 项目。不随附任何游戏文件；
请只对你有权处理的游戏使用。
