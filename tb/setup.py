"""Interactive wizard for DSH Agent model tiers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tb.config import load_config, save_config, worker_config
from tb.dsh import discover_models, register_setup_provider, setup_home
from tb.paths import DATA_DIR, TIERS, ensure_layout
from tb.prompt import ask, choose, confirm
from tb.worker import start_worker, stop_worker, worker_status

TIER_LABELS = {"high": "高级 high", "mid": "中级 mid", "low": "低级 low"}


def _route(worker: dict[str, Any]) -> str:
    if not worker.get("model"):
        return "跟随 Profile 默认模型"
    return f"{worker.get('dsh_provider') or 'deepseek-official'} / {worker['model']}"


def _pick_route(candidate: dict[str, Any], data_dir: Path) -> tuple[str, str]:
    old_provider = str(candidate.get("dsh_provider") or "")
    old_model = str(candidate.get("model") or "")
    mode = choose(
        "如何选择模型？",
        [("default", "跟随 Profile 默认模型"), ("discover", "从 DSH 注册的模型中选择"), ("manual", "手动输入 Provider 和 Model")],
        default=1 if old_model else 0,
    )
    if mode == "default":
        return "", ""
    if mode == "discover":
        print("正在启动 DSH 读取模型目录（不发起推理）…", flush=True)
        routes = discover_models(candidate, data_dir)
        if routes:
            providers = list(routes)
            provider = choose("选择 DSH Provider：", providers, default=providers.index(old_provider) if old_provider in routes else 0)
            models = routes[provider]
            model = choose("选择 DSH Model：", models, default=models.index(old_model) if old_model in models else 0)
            return provider, model
        print("未读到 DSH 模型目录。请确认 Profile、插件和登录状态，或手动输入已知的 Provider / Model。")
    return (
        ask("DSH Provider ID", default=old_provider, allow_empty=False),
        ask("DSH Model ID", default=old_model, allow_empty=False),
    )


def _configure_one(tier: str, cfg: dict[str, Any], data_dir: Path) -> bool:
    print(f"正在配置 {TIER_LABELS[tier]} 模型档位（DSH Agent）")
    resolved = worker_config(cfg, tier)
    raw_workers = cfg.get("workers") or {}
    raw_worker = raw_workers.get(tier) or {}
    if not isinstance(raw_worker, dict):
        raise ValueError(f"workers.{tier} 必须是映射")
    if raw_worker.get("profile") and not str(raw_worker["profile"]).startswith("inline:"):
        print("该档位使用命名 Profile；请通过 tb config set 修改，避免向导意外复制共享配置。")
        return False
    # Edit only persisted values. worker_config() also returns derived tier,
    # resource and inline-profile metadata which must not be written back.
    worker = dict(raw_worker)
    candidate = dict(worker)
    existing_dsh = resolved["provider"] == "dsh"
    if not existing_dsh:
        candidate.update(model="", dsh_provider="", base_url="", api_key_env="", dsh_api_key_env="")
    candidate["provider"] = "dsh"
    if "executor" in candidate:
        candidate["executor"] = "dsh"
    candidate.pop("profile", None)  # only legacy derived inline:* reached here
    home = setup_home(candidate, data_dir if existing_dsh else None)
    candidate["dsh_home"] = str(Path(ask("DSH_HOME", default=str(home))).expanduser().resolve())
    default_profile = str(candidate.get("dsh_profile") or "headless")
    if not existing_dsh and default_profile == "headless":
        if (Path(candidate["dsh_home"]) / "profiles" / "tb-agent" / "package.json").is_file():
            default_profile = "tb-agent"
    candidate["dsh_profile"] = ask("DSH Profile（使用独立的 Headless Profile）", default=default_profile)
    if candidate["dsh_profile"] in {"desktop", "web"}:
        print("请使用 headless 或基于 headless 的独立 Profile，不要复用桌面或 Web Profile。")
        return False
    provider, model = _pick_route(candidate, data_dir)
    candidate.update(dsh_provider=provider or candidate.get("dsh_provider", ""), model=model)
    # A blank model disables the overlay and keeps any old credential mapping.
    # An explicit provider switch must not carry the old route's credentials.
    if existing_dsh and provider and provider != (worker.get("dsh_provider") or "deepseek-official"):
        candidate.update(base_url="", api_key_env="", dsh_api_key_env="")
    print(f"即将保存 {TIER_LABELS[tier]} 模型 · DSH [{candidate['dsh_profile']}] · {_route(candidate)}")
    if not confirm("确认保存这次配置？", default=True):
        print("已放弃这次修改。")
        return False
    config_path = data_dir / "config.yaml"
    register_setup_provider(candidate, data_dir)
    save_config(
        {**cfg, "workers": {**cfg["workers"], tier: candidate}},
        config_path,
        expected_revision=int(cfg.get("config_revision", 0)),
    )
    # The next tier must build on the persisted revision and any additive
    # changes merged by save_config(), not on this wizard's original snapshot.
    cfg.clear()
    cfg.update(load_config(config_path))
    print(f"已保存 {tier} 模型档位 DSH Agent 配置。")
    return True


def _maybe_restart(data_dir: Path) -> None:
    status = worker_status(data_dir=data_dir)
    if not status.get("running"):
        return
    if not confirm("Worker 正在运行，立即重启会中断正在执行的任务。确认重启？", default=False):
        print("稍后可用 tb worker restart 手动重启。")
        return
    stop_worker(data_dir=data_dir)
    state = start_worker(data_dir=data_dir)
    print(f"已重启 worker pid={state.get('pid')}")


def run_setup(data_dir: Path | None = None) -> int:
    data_dir = data_dir or DATA_DIR
    print("tb DSH Agent 模型档位配置向导：Provider、模型和凭据由 DSH 管理，不改变任务与验收协议。")
    print("将依次配置 high / mid / low 三档模型；单 Worker 按到达顺序取活，档位只决定模型。")
    try:
        ensure_layout(data_dir)
        cfg = load_config(data_dir / "config.yaml")
        saved = [tier for tier in TIERS if _configure_one(tier, cfg, data_dir)]
        if not saved:
            print("没有保存任何更改。")
            return 0
        _maybe_restart(data_dir)
        print("配置完成。可以用 tb list worker 查看，或 tb enqueue 试跑一条任务。")
        return 0
    except KeyboardInterrupt:
        print("\n已取消。已经确认保存的模型档位不会回滚。")
        return 130
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"tb: {exc}")
        return 1
