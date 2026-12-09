"""数据爬取与预处理子包。

每个脚本都支持：
- 独立的 CLI 入口
- 断点续传（data/.fetched_*.json）
- 指数退避重试
- tqdm 进度条
"""

__all__ = [
    "fetch_daily",
    "fetch_market_value",
    "fetch_annual",
    "build_unified",
    "update_all",
]
