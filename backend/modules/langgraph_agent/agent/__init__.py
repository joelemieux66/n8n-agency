"""Vendored LangGraph graphs for the agent fleet (originally the standalone ops-triage project).

Self-contained subpackage: nothing in here imports the dashboard (`backend.*`),
so `langgraph dev` / Studio can load `studio.py` without dragging in the app.
The dashboard side (runner.py, tools_local.py) lives one level up and composes
this package's `build_graph` factory with its own in-process toolset.
"""
