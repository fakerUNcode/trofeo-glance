"""CLI helper (like `glance emit`) to push external agent status & quota updates."""
from __future__ import annotations

import argparse
import json
from urllib.request import Request, urlopen


def main() -> int:
    parser = argparse.ArgumentParser(description="向 Trofeo Glance 推送智能体状态或额度")
    parser.add_argument("--url", default="http://127.0.0.1:8765", help="Trofeo Glance 服务地址")
    parser.add_argument("--id", dest="agent_id", default=None, help="唯一智能体 ID")
    parser.add_argument("--provider", default="custom", help="品牌图标: antigravity/codex/claude/gemini/cursor/custom")
    parser.add_argument("--agent", dest="display_name", default="Custom Agent", help="显示名称")
    parser.add_argument(
        "--status",
        default="working",
        choices=["working", "needs_approval", "needs_input", "error", "done", "stale", "idle"],
    )
    parser.add_argument("--title", default="外部任务", help="任务标题")
    parser.add_argument("--prompt", default="", help="输出的重要提示词 / 审批说明")
    parser.add_argument("--model", default="", help="模型名称")
    parser.add_argument("--quota-5h", type=float, default=None, help="5小时剩余额度百分比 (0-100)")
    parser.add_argument("--quota-7d", type=float, default=None, help="本周剩余额度百分比 (0-100)")
    parser.add_argument("--reset-5h", default="", help="5小时重置描述")
    parser.add_argument("--reset-7d", default="", help="本周重置描述")
    parser.add_argument("--remove", action="store_true", help="移除该智能体")
    args = parser.parse_args()

    payload: dict = {
        "agent_id": args.agent_id or f"cli:{args.provider}",
        "provider": args.provider,
        "display_name": args.display_name,
        "status": args.status,
        "task_title": args.title,
        "important_prompt": args.prompt,
        "model_name": args.model,
        "remove": args.remove,
    }
    if args.quota_5h is not None or args.quota_7d is not None:
        payload["quota"] = {
            "has_limit": True,
            "quota_5h": args.quota_5h,
            "quota_7d": args.quota_7d,
            "reset_5h": args.reset_5h,
            "reset_7d": args.reset_7d,
        }

    req = Request(
        f"{args.url.rstrip('/')}/api/agent",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req, timeout=5) as resp:
        print(resp.read().decode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
