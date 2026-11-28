"""业务路由汇总：通用资源路由 + 跨模块会展引擎 + 施工签到。"""
from __future__ import annotations

from app.routers.checkin_routes import checkin_router
from app.routers.resource import router as resource_router
from app.routers.exhibition_routes import exhibition_router

# Match fixed exhibition / checkin paths before /api/{module}/{entry_id}.
ROUTERS = [exhibition_router, checkin_router, resource_router]
