# P16_CROSS_SECTIONAL_RELATIVE_STRENGTH_ROTATION — CODEX — 04_IMPLEMENTATION_TASKS
You MUST:
1) Extend the existing registered adapter under `src/strategies/`. Start with the [setup-family implementation map](../../SETUP_FAMILY_IMPLEMENTATION_MAP.md) and reuse its existing data, trigger, risk and lifecycle owners.
2) Implement exhaustive `strategy_policy.py` with:
   - stock selection tunables
   - SF/XL/C/K/SCP/MCP/LVL/ZONES/INV mapping tables
3) Implement runner logic producing TradeIntents with SF/XL/C/K/INV trace fields
4) Implement strategy-local tests
5) Verify the existing E19 registration and orchestrator path end to end
6) Run mandatory verification and write PR_VERIFICATION_REPORT.md

Stop only when checklist is fully green.

END
