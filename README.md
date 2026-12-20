# 织帧 Frameweave

把 AE 式图层编排带进 Blender：在同一条时间轴上拖动物体的入点、出点和关键帧，安排机位切换，也能双击进入集合的内部时间轴。

## 安装 1.3.0

1. [下载 Frameweave-1.3.0.zip](https://github.com/zhemulz/Frameweave/raw/refs/heads/main/downloads/Frameweave-1.3.0.zip)，不要解压。
2. Blender → 编辑 → 偏好设置 → 获取扩展 → 右上角菜单 → **从磁盘安装**。
3. 打开时间轴，点击顶栏的 **织帧**。按钮被挤掉时，拉高或拉宽时间轴。

扩展要求 Blender 4.5 或更高版本。主要功能已在 Blender 5.3.1（Windows）验证，未逐版或逐平台测试。示例文件建议用 Blender 5.3.1 或更新版本打开。

## 先试这些

| 操作 | 效果 |
| --- | --- |
| 拖图层条中间 / 拖边缘 | 整段移动 / 只改出现与消失的时间 |
| 把摄像机加入织帧 | 按图层时段自动切机位；重叠时上层优先 |
| 点图层名，再按 Delete | 只移出织帧，不删除对象与原有动画 |
| 选中集合，右键「集合 → 预合成」 | 双击图层进入独立的局部时间轴 |
| 在织帧时间轴内按 Tab | 查看并跳转父级、子级与同级预合成 |
| 从大纲按住 Alt + 左键拖对象 | 拖到主时间轴并按落点建立图层 |

另有数值/速度曲线、缓动预设、材质关键帧、父子关联，以及图片、视频和音频导入。预合成目前只包装本地、独占的集合；物体条支持一个连续时段。不导入 AE 工程。

- [完整中文操作说明](README.zh-CN.md)
- [预合成示例工程](https://github.com/zhemulz/Frameweave/raw/refs/heads/main/examples/Frameweave-1.3-Precomp-Demo.blend)

## 许可证

[GPL-3.0-or-later](LICENSE.txt)。织帧是独立开发的 Blender 扩展，与 Adobe、Easeline 或 Motion Toolbox 无隶属关系。
