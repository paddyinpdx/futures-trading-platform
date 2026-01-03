"""
Simulation Router

Handles replay/simulation mode for historical data playback.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, Request

from utils.dependencies import get_db, get_trading_engine, get_tts
from utils.logger import log_info, log_error
from utils.broadcaster import broadcast_replay_message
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


@router.post("/start")
async def start_replay(
    request: Request,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    tts=Depends(get_tts)
):
    """
    Start a replay session.

    Body: {
        "start_time": "2024-12-18T10:00:00-08:00",
        "end_time": "2024-12-18T12:00:00-08:00",
        "speed": 3.0
    }
    """
    global _simulation_engine

    data = await request.json()

    try:
        start_time = datetime.fromisoformat(data['start_time'])
        end_time = datetime.fromisoformat(data['end_time'])
        speed = data.get('speed', 1.0)

        # Create simulation engine if needed
        if not _simulation_engine:
            from simulation_engine import SimulationEngine

            # Create wrapper to pass kokoro_tts to process_and_broadcast_alert
            async def tts_wrapper(text, voice, icons):
                await process_and_broadcast_alert(tts, text, voice, icons)

            _simulation_engine = SimulationEngine(
                db,
                engine,
                broadcast_replay_message,
                tts_func=tts_wrapper
            )

        # Start replay
        session_id = await _simulation_engine.start_replay(start_time, end_time, speed)

        log_info(f"Replay started: {session_id}")

        return {
            "status": "started",
            "session_id": str(session_id),
            "start_time": start_time.isoformat(),
            "end_time": end_time.isoformat(),
            "speed": speed
        }

    except ValueError as e:
        return {"error": str(e)}
    except Exception as e:
        log_error(f"Failed to start replay: {e}")
        return {"error": f"Failed to start replay: {str(e)}"}


@router.post("/pause")
async def pause_replay():
    """Pause the current replay session."""
    if not _simulation_engine:
        return {"error": "No replay session active"}

    try:
        await _simulation_engine.pause()
        return {"status": "paused"}
    except RuntimeError as e:
        return {"error": str(e)}
    except Exception as e:
        log_error(f"Failed to pause replay: {e}")
        return {"error": f"Failed to pause: {str(e)}"}


@router.post("/resume")
async def resume_replay():
    """Resume the current replay session."""
    if not _simulation_engine:
        return {"error": "No replay session active"}

    try:
        await _simulation_engine.resume()
        return {"status": "resumed"}
    except RuntimeError as e:
        return {"error": str(e)}
    except Exception as e:
        log_error(f"Failed to resume replay: {e}")
        return {"error": f"Failed to resume: {str(e)}"}


@router.post("/stop")
async def stop_replay():
    """Stop the current replay session."""
    if not _simulation_engine:
        return {"error": "No replay session active"}

    try:
        await _simulation_engine.stop()
        return {"status": "stopped"}
    except Exception as e:
        log_error(f"Failed to stop replay: {e}")
        return {"error": f"Failed to stop: {str(e)}"}


@router.patch("/speed")
async def update_replay_speed(request: Request):
    """
    Update replay playback speed.

    Body: {"speed": 3.0}
    """
    if not _simulation_engine:
        return {"error": "No replay session active"}

    data = await request.json()
    speed = data.get('speed', 1.0)

    try:
        await _simulation_engine.set_speed(speed)
        return {"status": "ok", "speed": speed}
    except Exception as e:
        log_error(f"Failed to update speed: {e}")
        return {"error": f"Failed to update speed: {str(e)}"}


@router.get("/status")
async def get_replay_status():
    """Get current replay session status."""
    if not _simulation_engine:
        return {"active": False, "replay_mode": False}

    return _simulation_engine.get_status()
