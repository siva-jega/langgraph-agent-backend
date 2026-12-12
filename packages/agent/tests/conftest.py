"""Ensure shared services can resolve settings when tests import tool modules."""

import os

# Tests never talk to LangSmith; keep tracing off even if a developer's shell enables it.
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

from app.core.config import app_settings
from common.project_settings import bind_project_settings

bind_project_settings(lambda: app_settings)
