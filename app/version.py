"""BiliNote Mini 版本号（唯一来源）。

发布新版本时只需改这里的 APP_VERSION，并同步 pyproject.toml 的 version：
- exe 的 Windows「文件属性 → 详细信息」版本资源（bilinote.spec 读取此处）
- launcher.py 启动横幅
- /api/sys_health 的 version 字段与网页顶栏 .ver-tag
"""

APP_VERSION = "1.0.1"


def version_tuple() -> tuple[int, int, int, int]:
    nums = [int(part) for part in APP_VERSION.split(".") if part.isdigit()]
    while len(nums) < 4:
        nums.append(0)
    return tuple(nums[:4])  # type: ignore[return-value]
