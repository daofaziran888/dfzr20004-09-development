"""业务路由汇总：专用联动路由在前，通用资源路由在后。"""
from __future__ import annotations

from app.routers import observation_routes, pipeline_routes, resource

ROUTERS = [observation_routes, pipeline_routes, resource]
