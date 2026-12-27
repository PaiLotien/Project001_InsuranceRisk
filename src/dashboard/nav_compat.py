"""导航更名兼容层：批量预警通知、重点事项跟踪沿用旧路由名，旧链接不失效。"""

# 侧栏导航的新页面名（顺序即展示顺序）。
NAV_PAGES = [
    "监测总览",
    "数据质量",
    "预警中心",
    "归因分析",
    "批量预警通知",
    "重点事项跟踪",
    "行业对标",
    "AI 风控顾问",
    "系统设置",
]

# 旧页面名 → 新页面名。查询参数 ?page=旧名 与旧路由入口仍可用。
LEGACY_PAGE_ALIASES = {
    "预警通知": "批量预警通知",
    "处置跟踪": "重点事项跟踪",
}


def resolve_page(name):
    """把任意历史/当前页面名解析为 NAV_PAGES 中的新名；未知名称原样返回。"""
    return LEGACY_PAGE_ALIASES.get(name, name)


def nav_index(name, default=0):
    """返回页面名在 NAV_PAGES 中的下标；无法解析时回退默认页。"""
    resolved = resolve_page(name)
    return NAV_PAGES.index(resolved) if resolved in NAV_PAGES else default
