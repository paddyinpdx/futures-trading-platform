"""
Simulation Router

Handles replay/simulation mode for historical data playback.
"""

from fastapi import APIRouter, Depends

from schemas.responses import SimulationStartResponse, SimulationStatusResponse
from schemas.simulation import ReplaySpeedUpdate, ReplayStartRequest
from utils.broadcaster import broadcast_replay_message
from utils.dependencies import get_db, get_trading_engine, get_tts
from utils.exceptions import NoActiveSessionError, ValidationError
from utils.logger import log_error, log_info
from utils.speech import process_and_broadcast_alert

router = APIRouter(prefix="/simulation", tags=["Simulation"])

# Global simulation engine instance (per-process state)
_simulation_engine = None


def get_simulation_engine():
    """Get the current simulation engine instance."""
    global _simulation_engine
    return _simulation_engine


def set_simulation_engine(engine):
    """Set the simulation engine instance."""
    global _simulation_engine
    _simulation_engine = engine


@router.post("/start", response_model=SimulationStartResponse)
async def start_replay(
    body: ReplayStartRequest,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    tts=Depends(get_tts),
) -> SimulationStartResponse:
    """Start a replay session for historical data playback."""
    global _simulation_engine

    try:
        # Create simulation engine if needed
        if not _simulation_engine:
            from simulation.engine import SimulationEngine

            # Create wrapper to pass kokoro_tts to process_and_broadcast_alert
            async def tts_wrapper(text, voice, icons):
                await process_and_broadcast_alert(tts, text, voice, icons)

            _simulation_engine = SimulationEngine(
                db, engine, broadcast_replay_message, tts_func=tts_wrapper
            )

        # Start replay
        session_id = await _simulation_engine.start_replay(
            body.start_time, body.end_time, body.speed
        )

        log_info(f"Replay started: {session_id}")

        return {
            "status": "started",
            "session_id": str(session_id),
            "start_time": body.start_time.isoformat(),
            "end_time": body.end_time.isoformat(),
            "speed": body.speed,
        }

    except ValueError as e:
        raise ValidationError(str(e), code="INVALID_REPLAY_PARAMS")
    except Exception as e:
        log_error(f"Failed to start replay: {e}")
        raise


@router.patch("/pause", response_model=SimulationStatusResponse)
async def pause_replay() -> SimulationStatusResponse:
    """Pause the current replay session."""
    if not _simulation_engine or not _simulation_engine.session_id:
        raise NoActiveSessionError()

    try:
        await _simulation_engine.pause()
        return {"status": "paused"}
    except RuntimeError as e:
        raise ValidationError(str(e), code="INVALID_STATE")
    except Exception as e:
        log_error(f"Failed to pause replay: {e}")
        raise


@router.patch("/resume", response_model=SimulationStatusResponse)
async def resume_replay() -> SimulationStatusResponse:
    """Resume the current replay session."""
    if not _simulation_engine or not _simulation_engine.session_id:
        raise NoActiveSessionError()

    try:
        await _simulation_engine.resume()
        return {"status": "resumed"}
    except RuntimeError as e:
        raise ValidationError(str(e), code="INVALID_STATE")
    except Exception as e:
        log_error(f"Failed to resume replay: {e}")
        raise


@router.patch("/stop", response_model=SimulationStatusResponse)
async def stop_replay() -> SimulationStatusResponse:
    """Stop the current replay session."""
    if not _simulation_engine or not _simulation_engine.session_id:
        raise NoActiveSessionError()

    try:
        await _simulation_engine.stop()
        return {"status": "stopped"}
    except Exception as e:
        log_error(f"Failed to stop replay: {e}")
        raise


@router.patch("/speed", response_model=SimulationStatusResponse)
async def update_replay_speed(body: ReplaySpeedUpdate) -> SimulationStatusResponse:
    """Update replay playback speed."""
    if not _simulation_engine or not _simulation_engine.session_id:
        raise NoActiveSessionError()

    try:
        await _simulation_engine.set_speed(body.speed)
        return {"status": "ok", "speed": body.speed}
    except Exception as e:
        log_error(f"Failed to update speed: {e}")
        raise


@router.get("/status", response_model=SimulationStatusResponse)
async def get_replay_status() -> SimulationStatusResponse:
    """Get current replay session status."""
    if not _simulation_engine:
        return {"active": False, "replay_mode": False}

    return _simulation_engine.get_status()
