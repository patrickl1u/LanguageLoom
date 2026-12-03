"""Root composition for independently owned web feature routers."""

from __future__ import annotations

from fastapi import APIRouter

from .add_routes import router as add_router
from .admin.routes import router as admin_router
from .browse_routes import router as browse_router
from .note_routes import router as note_router
from .profile_routes import router as profile_router
from .registration_routes import router as registration_router
from .status_routes import router as status_router
from .translation_routes import router as translation_router

router = APIRouter()
router.include_router(add_router)
router.include_router(admin_router)
router.include_router(browse_router)
router.include_router(note_router)
router.include_router(profile_router)
router.include_router(registration_router)
router.include_router(status_router)
router.include_router(translation_router)
