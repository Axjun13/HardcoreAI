from __future__ import annotations
import logging
import os
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlmodel import select
from core.security import get_current_user_id
from db.models import CodeFileRow, ProjectRow
from db.session import db_session
from services.projects import get_project_or_404
from .hal_codegen import generate_hal_files, hal_capabilities, UnsupportedFamilyError
from .arduino_codegen import arduino_capabilities, generate_arduino_files
from .espidf_codegen import espidf_capabilities, generate_espidf_files
from boards.registry import registry
from boards.device import uses_arduino_framework, uses_espidf_framework
from boards.stm32_metadata import validate_peripherals
from services.hal_params import HALConfigError

logger = logging.getLogger(__name__)
router = APIRouter()


class PeripheralConfig(BaseModel):
    id: str
    label: str
    mode: str
    params: dict = {}


class PinSetting(BaseModel):
    pin: str
    signal: str = ""
    mode: str = ""
    pull: str = ""
    speed: str = ""
    label: str = ""


class GenerateHALRequest(BaseModel):
    project_id: str
    board: str
    peripherals: list[PeripheralConfig]
    pins: list[PinSetting] = []  # only the pins the user edited in the pin editor


class GeneratedFile(BaseModel):
    path: str
    content: str


class GenerateHALResponse(BaseModel):
    files: list[GeneratedFile]


def capabilities_for(board: str) -> dict:
    device = registry.get(board)
    if device and uses_arduino_framework(device):
        return arduino_capabilities(board)
    if device and uses_espidf_framework(device):
        return espidf_capabilities(board)
    return hal_capabilities(board)


@router.get("/api/generate-hal/capabilities")
def generate_hal_capabilities(board: str, user_id: str = Depends(get_current_user_id)) -> dict:
    """Peripherals and settings the generator really produces for this board."""
    try:
        return capabilities_for(board)
    except UnsupportedFamilyError as e:
        return {"framework": "none", "family": "", "chip_data": False, "pins": False,
                "peripherals": {}, "reason": str(e)}


@router.post("/api/generate-hal", response_model=GenerateHALResponse)
def generate_hal(
    req: GenerateHALRequest,
    user_id: str = Depends(get_current_user_id),
) -> GenerateHALResponse:
    logger.info("[HAL] board=%s peripherals=%s", req.board, [p.id for p in req.peripherals])

    with db_session(user_id) as session:
        # Use the exact same lookup all other routes use
        project = get_project_or_404(session, req.project_id, user_id)

        # Generate file contents
        peripheral_dicts = [
            {"id": p.id, "label": p.label, "mode": p.mode, "params": p.params}
            for p in req.peripherals
        ]
        try:
            caps = capabilities_for(req.board)["peripherals"]
            unsupported = [p["id"] for p in peripheral_dicts if p["id"] not in caps]
            if unsupported:
                raise HTTPException(
                    status_code=400,
                    detail=f"Can't generate {', '.join(unsupported)} for {req.board}.",
                )
            device = registry.get(req.board)
            if uses_arduino_framework(device):
                generated = generate_arduino_files(board=req.board, peripherals=peripheral_dicts)
            elif uses_espidf_framework(device):
                generated = generate_espidf_files(board=req.board, peripherals=peripheral_dicts)
            else:
                if device:
                    validation = validate_peripherals(
                        device.mcu,
                        [p["id"] for p in peripheral_dicts if p["id"] not in ("systick", "sys")],
                    )
                    if validation.get("metadata_available") and validation.get("missing"):
                        raise HTTPException(
                            status_code=400,
                            detail=(
                                f"{device.mcu} does not expose: "
                                f"{', '.join(validation['missing'])}"
                            ),
                        )
                generated = generate_hal_files(
                    board=req.board,
                    peripherals=peripheral_dicts,
                    pins=[pin.model_dump() for pin in req.pins],
                )
        except (UnsupportedFamilyError, HALConfigError) as e:
            raise HTTPException(status_code=400, detail=str(e))

        written: list[GeneratedFile] = []

        for rel_path, content in generated.items():
            # Upsert into DB so the file explorer sees it
            existing = session.exec(
                select(CodeFileRow).where(
                    CodeFileRow.project_id == project.id,
                    CodeFileRow.path == rel_path,
                )
            ).first()

            if existing:
                existing.content = content
                session.add(existing)
            else:
                session.add(CodeFileRow(
                    project_id=project.id,
                    path=rel_path,
                    language="c",
                    content=content,
                ))

            # Also write to disk if project has a folder path
            if project.path:
                full_path = os.path.join(project.path, rel_path)
                os.makedirs(os.path.dirname(full_path), exist_ok=True)
                with open(full_path, "w", encoding="utf-8") as f:
                    f.write(content)

            written.append(GeneratedFile(path=rel_path, content=content))
            logger.info("[HAL] Wrote %s", rel_path)

        session.commit()

    logger.info("[HAL] Done — %d files", len(written))
    return GenerateHALResponse(files=written)
