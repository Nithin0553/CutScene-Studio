"""CutSceneAI Studio local-only API for immutable Unity -> Unreal trial handoffs.

No fake engine connection, no remote exposure and no filesystem writes to source.
This service uses the existing repository's studio_candidate.prepare_candidate.
Actual Unreal work runs separately in the Unreal editor bridge worker.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import sys
import threading
import uuid
from datetime import UTC, datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = Path.home() / '.cutscene-studio' / 'runs'
MAX_BODY = 64 * 1024
TOKEN = secrets.token_urlsafe(32)
LOCK = threading.RLock()


def load_json(path: Path) -> dict[str, Any]:
    obj = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(obj, dict):
        raise TypeError('Expected a JSON object: ' + str(path))
    return obj


def atomic_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    os.replace(temp, path)


def config_check(payload: dict[str, Any]) -> dict[str, Any]:
    keys = ('csir', 'mapping', 'target_project', 'level_path')
    for key in keys:
        if not isinstance(payload.get(key), str) or not payload[key].strip():
            raise ValueError('Missing required ' + key)
    csir, mapping, target = (
        Path(payload[key]).expanduser().resolve() for key in keys[:3]
    )
    source_project_text = str(payload.get('unity_project') or '').strip()
    unity_project = Path(source_project_text).expanduser().resolve() if source_project_text else None
    scope = str(payload.get('source_scope') or '').replace('\\', '/').strip('/')
    if unity_project is not None:
        if not (unity_project / 'Assets').is_dir():
            raise ValueError('Unity project folder must contain Assets/.')
        if not (scope == 'Assets' or scope.startswith('Assets/')) or '..' in scope.split('/') or not (unity_project / scope).is_dir():
            raise ValueError('Choose a real Unity source scope under Assets/.')
    capture_text = str(payload.get('capture') or '').strip()
    capture = Path(capture_text).expanduser().resolve() if capture_text else None
    for title, path in [('Unity CSIR', csir), ('Target mapping', mapping),
                        ('Unreal .uproject', target)]:
        if not path.is_file():
            raise ValueError(f'{title} not found: {path}')
    if target.suffix.lower() != '.uproject':
        raise ValueError('Target must be a real Unreal .uproject file.')
    if payload.get('skeletal_root_world_lock') and capture is None:
        raise ValueError('Experimental skeletal root correction requires Unity CineTwin capture.')
    level = payload['level_path'].strip()
    auto_create_level = bool(payload.get('auto_create_level', False))
    if auto_create_level:
        if level != '/Game/CutSceneAI/AutoTransfer/L_Studio_Fresh':
            raise ValueError('Unsafe automatic level path; reconnect the Unreal project.')
        content_map = target.parent / 'Content' / 'CutSceneAI' / 'AutoTransfer' / 'L_Studio_Fresh.umap'
        if content_map.exists():
            raise ValueError('Proposed new level already exists; Scan again to use the saved level.')
    if not level.startswith('/Game/') or '..' in level.split('/') or level.endswith('/'):
        raise ValueError('Target level must be a valid /Game/... asset path.')
    source_data = load_json(csir)
    if source_data.get('schema_version') != '0.1.0' or source_data.get('source', {}).get('engine') != 'unity':
        raise ValueError('Select a Unity CSIR v0.1.0 file.')
    if capture is not None:
        if not capture.is_file():
            raise ValueError('CineTwin capture not found: ' + str(capture))
        capture_data = load_json(capture)
        if capture_data.get('kind') != 'cinetwin.behavior_capture' or capture_data.get('cutscene_id') != source_data.get('cutscene_id'):
            raise ValueError('CineTwin capture does not match this Unity cutscene.')
    def seconds(value):
        if not isinstance(value, dict):
            return None
        rate = value.get('rate') or {}
        denominator = float(rate.get('numerator', 0))
        multiplier = float(rate.get('denominator', 1))
        if denominator <= 0:
            return None
        return float(value.get('value', 0)) * multiplier / denominator

    timing = source_data.get('timing') or {}
    start_sec, end_sec = seconds(timing.get('playback_start')), seconds(timing.get('playback_end'))
    duration = end_sec - start_sec if start_sec is not None and end_sec is not None else None
    display_rate = timing.get('display_rate') or timing.get('source_rate') or {}
    fps = (round(float(display_rate.get('numerator', 0)) / float(display_rate.get('denominator', 1)), 3)
           if isinstance(display_rate, dict) and float(display_rate.get('denominator', 1)) > 0 else None)
    mapping_data = load_json(mapping)
    sequence = mapping_data.get('sequence_asset_path')
    if not isinstance(sequence, str) or not sequence.startswith('/Game/'):
        raise ValueError('Target mapping is missing its /Game/... sequence path.')
    if mapping_data.get('overwrite_sequence') is True:
        raise ValueError('The target mapping requests sequence overwriting.')
    track_types = {}
    for track in source_data.get('tracks', []):
        category = str(track.get('ced_type') or 'unknown')
        track_types[category] = track_types.get(category, 0) + 1
    return {'csir': str(csir), 'capture': str(capture) if capture else '', 'mapping': str(mapping),
            'unity_project': str(unity_project) if unity_project else '', 'source_scope': scope,
            'source_rights_confirmed': bool(payload.get('source_rights_confirmed', False)),
            'auto_create_level': auto_create_level,
            'target_project': str(target), 'level_path': level,
            'skeletal_root_world_lock': bool(payload.get('skeletal_root_world_lock', False)),
            'cutscene_id': str(source_data['cutscene_id']),
            'scene_name': source_data.get('name') or source_data.get('title') or csir.stem,
            'source_track_count': len(source_data.get('tracks', [])),
            'source_entity_count': len(source_data.get('entities', [])),
            'source_fps': fps, 'source_duration_seconds': duration,
            'base_sequence': sequence, 'source_engine_version': str(source_data.get('source', {}).get('engine_version') or 'Unknown'),
            'track_types': track_types, 'source_capture_available': capture is not None,
             'scalar_property_mapping_count': len(mapping_data.get('scalar_property_mappings', []))
             if isinstance(mapping_data.get('scalar_property_mappings', []), list) else 0}


def worker_connected(folder: Path = WORKSPACE) -> dict[str, Any]:
    marker = folder / 'unreal-worker.json'
    if not marker.is_file():
        return {'connected': False}
    try:
        data = load_json(marker)
        tick = datetime.fromisoformat(str(data['heartbeat']))
        age = (datetime.now(UTC) - tick).total_seconds()
        return {'connected': 0 <= age < 8, 'project': data.get('project'),
                'level': data.get('level'), 'worker_version': data.get('worker'),
                'worker_source_sha256': data.get('worker_source_sha256'),
                'checkout_root': data.get('checkout_root'),
                'worker_instance_id': data.get('worker_instance_id'),
                'age_seconds': round(age, 1)}
    except (ValueError, TypeError, KeyError, OSError):
        return {'connected': False}



# v0.5 reused one heartbeat version for several different implementations.
# That allowed an older embedded Unreal Python runtime to accept manifests
# prepared using recently updated Studio source adapter code.
REQUIRED_WORKER_PROTOCOL = 'studio-editor-v0.6'


def worker_code_mismatch(worker: dict[str, Any]) -> str | None:
    """Reject a stale Unreal runtime before it can mutate a map.

    The source hash is captured once at Unreal module import (not recomputed
    on every heartbeat). It cannot silently update after a git pull.
    """
    if worker.get('worker_version') != REQUIRED_WORKER_PROTOCOL:
        return ('Unreal companion uses ' + str(worker.get('worker_version') or
                'an unidentified version') + ', but Studio requires ' +
                REQUIRED_WORKER_PROTOCOL + '.')
    expected_root = ROOT.resolve()
    reported_root = worker.get('checkout_root')
    # Path('') resolves to the host's current working directory, which could
    # accidentally match ROOT. An absent/nonabsolute value is never proof of
    # the live Unreal interpreter's module origin.
    if not isinstance(reported_root, str) or not reported_root.strip():
        return 'Unreal companion did not report a valid repository checkout.'
    if not Path(reported_root).is_absolute():
        return 'Unreal companion did not report a valid absolute repository checkout.'
    try:
        observed_root = Path(reported_root).resolve()
    except (OSError, ValueError, RuntimeError):
        return 'Unreal companion did not report a valid repository checkout.'
    if os.path.normcase(str(observed_root)) != os.path.normcase(str(expected_root)):
        return ('Unreal companion is running from a different CutSceneAI checkout. '
                'Use the same repository for Studio and Unreal.')
    expected_worker = ROOT / 'integrations' / 'unreal' / 'studio_local_editor_worker.py'
    actual_sha = str(worker.get('worker_source_sha256') or '')
    if actual_sha != hashlib.sha256(expected_worker.read_bytes()).hexdigest():
        return ('Unreal companion has cached an outdated Python worker from '
                'before the latest Studio update.')
    return None


def companion_upgrade_action(reason: str) -> str:
    return (reason + ' Save the target project, completely close Unreal Editor, '
            'restart Unreal Editor, and start the Python companion from this exact checkout. '
            'Prepare a new transfer candidate after reconnecting.')


AI_PREFLIGHT_MAX_AGE_SECONDS = 120


def request_ai_native_preflight(candidate_id: str, folder: Path = WORKSPACE) -> dict[str, Any]:
    """Submit a bounded read-only request, never an execution job."""
    active_path = folder / 'active-candidate.json'
    connection_path = folder / 'connection.json'
    active_bytes = active_path.read_bytes()
    connection_bytes = connection_path.read_bytes()
    active = json.loads(active_bytes.decode('utf-8-sig'))
    config = json.loads(connection_bytes.decode('utf-8-sig'))
    if (not candidate_id.isascii() or not candidate_id.replace('_', '').isalnum()
            or candidate_id != active.get('candidate_id') or not active.get('ai_analysis')):
        raise ValueError('Select the current AI candidate first.')
    if config.get('source_rights_confirmed') is not True:
        raise ValueError('Confirm source asset-copy rights first.')
    if (folder / 'active-job.json').exists():
        raise ValueError('A job is already active.')
    if not active.get('automatic_setup', {}).get('ready'):
        raise ValueError('Automatic asset setup is not ready.')
    worker = worker_connected(folder)
    if not worker.get('connected') or not worker.get('worker_instance_id'):
        raise ValueError('Connect the current Unreal companion first.')
    stale = worker_code_mismatch(worker)
    if stale:
        raise ValueError(stale)
    create_level = bool(config.get('auto_create_level'))
    if (os.path.normcase(str(worker.get('project') or '')) != os.path.normcase(config['target_project'])
            or (not create_level and worker.get('level') != config['level_path'])):
        raise ValueError('Open the selected staging project and level first.')
    if create_level and (not worker.get('level') or worker.get('level') == config['level_path']
                         or not _ai_auth_module().fresh_map_path_available(config)):
        raise ValueError('Fresh target map is not available; reconnect to inspect the destination.')
    request_path = folder / 'ai-native-preflight-request.json'
    if request_path.is_file():
        prior = load_json(request_path)
        age = (datetime.now(UTC) - datetime.fromisoformat(prior['requested_at'])).total_seconds()
        response_path = folder / 'ai-native-preflight-response.json'
        response = load_json(response_path) if response_path.is_file() else {}
        if (0 <= age < AI_PREFLIGHT_MAX_AGE_SECONDS
                and prior.get('worker_instance_id') == worker['worker_instance_id']
                and (not create_level or prior.get('observed_level') == worker.get('level'))
                and response.get('request_id') != prior.get('request_id')
                and prior.get('candidate_record_sha256') == hashlib.sha256(active_bytes).hexdigest()
                and prior.get('connection_sha256') == hashlib.sha256(connection_bytes).hexdigest()):
            return {'status': 'AI_NATIVE_PREFLIGHT_REQUESTED', 'request_id': prior['request_id'],
                    'execution_authorized': False}
    request = {
        'kind': 'cutsceneai.studio.ai_native_preflight_request',
        'request_id': uuid.uuid4().hex, 'candidate_id': candidate_id,
        'worker_instance_id': worker['worker_instance_id'],
        'worker_source_sha256': worker['worker_source_sha256'],
        'candidate_record_sha256': hashlib.sha256(active_bytes).hexdigest(),
        'connection_sha256': hashlib.sha256(connection_bytes).hexdigest(),
        'requested_at': datetime.now(UTC).isoformat(),
    }
    if create_level:
        request.update(create_level=True, expected_level=config['level_path'],
                       observed_level=worker['level'])
    # Invalidate old reports before publishing the new request.
    (folder / 'ai-native-preflight.json').unlink(missing_ok=True)
    atomic_json(request_path, request)
    return {'status': 'AI_NATIVE_PREFLIGHT_REQUESTED', 'request_id': request['request_id'],
            'execution_authorized': False}


def ai_native_preflight_status(folder: Path = WORKSPACE) -> dict[str, Any]:
    """Check a saved read-only inspection, never authorize or queue work.

    This is a local consistency check, not a substitute for repeating native
    inspection and immutable replay immediately before future execution.
    """
    def blocked(reason: str) -> dict[str, Any]:
        return {'status': 'AI_NATIVE_PREFLIGHT_REQUIRED', 'verified': False,
                'execution_authorized': False, 'reason': reason}

    def snapshot(path: Path):
        raw = path.read_bytes()
        return json.loads(raw.decode('utf-8-sig')), hashlib.sha256(raw).hexdigest()

    def digest(path: Path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    try:
        active, active_hash = snapshot(folder / 'active-candidate.json')
        config, config_hash = snapshot(folder / 'connection.json')
        if not active.get('ai_analysis'):
            return blocked('Prepare an AI-assisted candidate first.')
        if config.get('source_rights_confirmed') is not True:
            return blocked('Confirm source asset-copy rights first.')
        if (folder / 'active-job.json').exists():
            return blocked('A job is already active.')
        worker = worker_connected(folder)
        if not worker.get('connected'):
            return blocked('Unreal companion is not connected.')
        stale = worker_code_mismatch(worker)
        if stale:
            return blocked(stale)
        candidate_id = str(active['candidate_id'])
        if not candidate_id.isascii() or not candidate_id.replace('_', '').isalnum():
            return blocked('Invalid active candidate identity.')
        root = (folder / 'candidates').resolve()
        candidate = (root / candidate_id).resolve()
        if candidate.parent != root or candidate != Path(active['candidate_dir']).resolve():
            return blocked('Active candidate directory differs from the workspace.')
        request_path = folder / 'ai-native-preflight-request.json'
        request = load_json(request_path) if request_path.is_file() else None
        if request is not None:
            request_age = (datetime.now(UTC) - datetime.fromisoformat(request['requested_at'])).total_seconds()
            if (request.get('worker_instance_id') != worker.get('worker_instance_id')
                    or request.get('candidate_record_sha256') != active_hash
                    or request.get('connection_sha256') != config_hash
                    or (config.get('auto_create_level') and request.get('observed_level') != worker.get('level'))):
                return blocked('Inspection request no longer matches the active editor or candidate.')
            response_path = folder / 'ai-native-preflight-response.json'
            response = load_json(response_path) if response_path.is_file() else {}
            if response.get('request_id') != request.get('request_id'):
                if not 0 <= request_age < AI_PREFLIGHT_MAX_AGE_SECONDS:
                    return blocked('Inspection request expired; request a new inspection.')
                return {'status': 'AI_NATIVE_PREFLIGHT_REQUESTED', 'verified': False,
                        'execution_authorized': False, 'request_id': request['request_id'],
                        'reason': 'Waiting for read-only Unreal inspection.'}
            if response.get('status') != 'AI_NATIVE_PREFLIGHT_COMPLETED':
                return blocked(str(response.get('reason') or 'Native inspection failed.'))
        report, report_hash = snapshot(folder / 'ai-native-preflight.json')
        if request is not None and report.get('request_id') != request.get('request_id'):
            return blocked('Native report belongs to a different request.')
        age = (datetime.now(UTC) - datetime.fromisoformat(report['checked_at'])).total_seconds()
        if (report.get('kind') != 'cutsceneai.studio.ai_native_preflight'
                or report.get('status') != 'AI_NATIVE_SETUP_PREFLIGHT_PASSED'
                or not 0 <= age < AI_PREFLIGHT_MAX_AGE_SECONDS
                or not worker.get('worker_instance_id')
                or report.get('worker_instance_id') != worker['worker_instance_id']
                or report.get('worker_source_sha256') != worker['worker_source_sha256']):
            return blocked('Native inspection expired or belongs to another worker instance.')
        if any(report.get(flag) is not False for flag in (
                'execution_authorized', 'engine_generation_executed',
                'behavioral_fidelity_established')):
            return blocked('Native inspection is not read-only evidence.')
        if (report.get('candidate_id') != candidate_id
                or report.get('candidate_record_sha256') != active_hash
                or report.get('connection_sha256') != config_hash
                or report.get('sequence_path') != active['sequence_path']):
            return blocked('Active connection or candidate changed after inspection.')
        expected = os.path.normcase(config['target_project'])
        if (os.path.normcase(str(worker.get('project') or '')) != expected
                or os.path.normcase(str(report.get('observed_project') or '')) != expected
                or worker.get('level') != report.get('observed_level')
                or not _ai_auth_module().level_binding_matches(config, request or {}, report)):
            return blocked('Loaded Unreal project or level changed after inspection.')
        session, session_hash = snapshot(candidate / 'session.json')
        if (not session.get('ai_analysis')
                or session_hash != report.get('session_sha256')
                or session['session_id'] != report.get('session_id')
                or digest(candidate / 'automatic-setup.json') != report.get('automatic_setup_sha256')):
            return blocked('Immutable session or automatic setup changed after inspection.')
        if (session['source']['csir_path'] != config['csir']
                or session['target']['mapping_path'] != active['mapping_copy']
                or session['target']['sequence_asset_path'] != active['sequence_path']
                or os.path.normcase(str(session['target'].get('project_path') or '')) != expected):
            return blocked('Session no longer matches the selected source or destination.')
        artifacts = session['artifact_sha256']
        if set(artifacts) != {'ai-handoff.json', 'coverage-report.json', 'evidence.json',
                              'transfer-plan.json'} or artifacts != report.get('artifact_sha256'):
            return blocked('Artifact identity differs from native inspection.')
        if any(digest(candidate / name) != sha for name, sha in artifacts.items()):
            return blocked('Prepared artifact changed after native inspection.')
        inputs = [(session['source']['csir_path'], session['source']['sha256']),
                  (session['target']['mapping_path'], session['target']['mapping_sha256']),
                  (session['ai_analysis']['path'], session['ai_analysis']['sha256'])]
        capture = session.get('source_capture')
        if (capture['path'] if capture else '') != (config.get('capture') or ''):
            return blocked('Source capture differs from active connection.')
        if capture:
            inputs.append((capture['path'], capture['sha256']))
        if any(digest(Path(path)) != sha for path, sha in inputs):
            return blocked('Source, mapping, capture or AI evidence changed after inspection.')
        if (digest(folder / 'active-candidate.json') != active_hash
                or digest(folder / 'connection.json') != config_hash):
            return blocked('Active candidate or connection changed while checking evidence.')
        if digest(folder / 'ai-native-preflight.json') != report_hash:
            return blocked('Native inspection changed while checking evidence.')
        return {**report, 'verified': True, 'execution_authorized': False,
                'report_sha256': report_hash}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return blocked('Native inspection unavailable or invalid; inspect the active candidate again.')


def destination_readiness(folder: Path = WORKSPACE) -> dict[str, Any]:
    """Accept only a fresh Unreal-side preflight for the exact immutable plan.

    Without it, UI generation stays disabled and queue_trial refuses to submit.
    This rejects stale reports after reconnecting, repreparing, changing plan
    content, switching levels, or stopping Unreal Editor.
    """
    candidate_file = folder / 'active-candidate.json'
    if not candidate_file.is_file():
        return {'status': 'WAITING_FOR_PLAN', 'ready': False,
                'next_action': 'Prepare a transfer plan first.'}
    worker = worker_connected(folder)
    if not worker.get('connected'):
        return {'status': 'WAITING_FOR_UNREAL', 'ready': False,
                'next_action': 'Open the selected Unreal level and start the editor companion.'}
    if load_json(folder / 'connection.json').get('unity_project'):
        stale_reason = worker_code_mismatch(worker)
        if stale_reason:
            return {'status': 'UPGRADE_COMPANION', 'ready': False,
                    'next_action': companion_upgrade_action(stale_reason)}
    elif worker.get('worker_version') == 'studio-editor-v0.1':
        return {'status': 'UPGRADE_COMPANION', 'ready': False,
                'next_action': 'Unreal is running an obsolete Studio companion; restart Unreal Editor.'}
    candidate = load_json(candidate_file)
    connected = load_json(folder / 'connection.json')
    if connected.get('auto_create_level') and worker.get('level') != connected['level_path']:
        if os.path.normcase(str(worker.get('project') or '')) != os.path.normcase(connected['target_project']):
            return {'status': 'WRONG_TARGET', 'ready': False,
                    'next_action': 'Open the selected Unreal project before creating the new map.'}
        return {'status': 'NEW_LEVEL_REQUIRED', 'ready': False,
                'next_action': 'Studio will create a new empty target map when you approve Generate.'}
    candidate_id = str(candidate.get('candidate_id') or '')
    if not candidate_id.isascii() or not candidate_id.replace('_', '').isalnum():
        return {'status': 'CHECKING', 'ready': False, 'next_action': 'Prepare a valid candidate.'}
    plan_file = folder / 'candidates' / candidate_id / 'transfer-plan.json'
    report_file = folder / 'destination-readiness.json'
    def unavailable(reason: str) -> dict[str, Any]:
        return {'status': 'INSPECTION_UNAVAILABLE', 'ready': False,
                'next_action': reason}
    if not plan_file.is_file():
        return unavailable('Prepared transfer plan is missing. Return to Review and prepare a new plan.')
    if not report_file.is_file():
        return unavailable('The Unreal companion is connected, but has not produced a scene inspection. Check its Python log and restart the companion if needed.')
    try:
        report = load_json(report_file)
        stamp = datetime.fromisoformat(str(report['checked_at']))
        age = (datetime.now(UTC) - stamp).total_seconds()
        if not 0 <= age < 8 or report.get('kind') != 'cutsceneai.studio.destination_readiness':
            return unavailable('The scene inspection has expired or is invalid. Check the Unreal Python log and restart the editor companion.')
        if report.get('candidate_id') != candidate_id or report.get('sequence_path') != candidate.get('sequence_path'):
            return unavailable('Inspection belongs to a different transfer candidate. Restart the Unreal companion to inspect this plan.')
        if report.get('plan_sha256') != hashlib.sha256(plan_file.read_bytes()).hexdigest():
            return unavailable('The transfer plan changed after inspection. Return to Review and prepare a fresh plan.')
        if (os.path.normcase(str(report.get('expected_project', ''))) != os.path.normcase(connected['target_project'])
            or report.get('expected_level') != connected['level_path']):
            return unavailable('Inspection belongs to another project or level. Inspect the currently connected Unreal project.')
        if (os.path.normcase(str(report.get('observed_project', ''))) != os.path.normcase(connected['target_project'])
            or report.get('observed_level') != connected['level_path']):
            return {'status': 'WRONG_TARGET', 'ready': False,
                    'next_action': 'Open the connected Unreal project and selected level.'}
        return report
    except (KeyError, ValueError, OSError, TypeError):
        return unavailable('Unreal inspection report could not be read. Check the Unreal Python log and reconnect the editor companion.')


def review_flags(config: dict[str, Any], action_counts: dict[str, int]) -> list[str]:
    """Flag risky transfer scope without assuming different folders are always invalid."""
    flags = []
    seq_dir = str(config.get('base_sequence') or '').rsplit('/', 1)[0]
    level_dir = str(config.get('level_path') or '').rsplit('/', 1)[0]
    if seq_dir and level_dir and seq_dir != level_dir:
        flags.append(
            'MAPPING_NAMESPACE_DIFFERENCE: Mapping sequence folder ' + seq_dir +
            ' differs from loaded target level folder ' + level_dir +
            '. Confirm this mapping belongs to the selected Unreal project.')
    if int(action_counts.get('audio', 0)) > 0:
        flags.append(
            'AUDIO_TARGETS_UNVERIFIED: Audio tracks are planned, but this UI has not '
            'verified their SoundWave assets in the selected Unreal project.')
    return flags


def ai_model_memory_status() -> dict[str, Any]:
    """Inspect the same local service used by Studio inference; no model calls."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from packages.studio.ollama_provider import OllamaProvider

    return OllamaProvider(timeout=2).memory_status()


def _require_ai_model_memory_ready() -> None:
    status = ai_model_memory_status()
    if status.get('ready') is not True:
        raise ValueError(str(status.get('reason') or 'Ollama model memory status is unavailable.'))


def _analyze_source(csir: Path, report_path: Path) -> dict[str, Any]:
    """Run the single local agent and preserve its advisory source evidence."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from jsonschema import ValidationError

    from packages.studio.mapping_resources import MappingResources
    from packages.studio.ollama_provider import OllamaProvider
    from packages.studio.source_evidence import SourceEvidence
    from packages.studio.transfer_agent import TransferAgent

    try:
        source = SourceEvidence(load_json(csir), MappingResources())
    except ValidationError as exc:
        raise ValueError('Source CSIR failed AI schema validation.') from exc
    provider = OllamaProvider()
    if provider.model not in provider.models():
        raise ValueError('Required local Ollama model is unavailable: ' + provider.model)
    # One graph and one provider for the scene. Shared Ollama instances use
    # the existing bounded idle keep-alive; do not forcibly unload other users' models.
    report = source.analyze_scene(TransferAgent(provider))
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open('x', encoding='utf-8', newline='\n') as handle:
        json.dump(report, handle, indent=2, allow_nan=False)
    counts = report['decision_counts']
    if report['provider_failed'] or counts['failed'] or counts['not_analyzed']:
        raise ValueError('AI source analysis requires review; no candidate prepared. '
                         'Report: ' + str(report_path))
    return report


def prepare(folder: Path = WORKSPACE, options: dict[str, Any] | None = None) -> dict[str, Any]:
    """Call the existing, source-authenticated transfer backend; never overwrite."""
    config = load_json(folder / 'connection.json')
    config_check(config)  # Recheck input files, target existence and source identity.
    if str(ROOT / 'tools') not in sys.path:
        sys.path.insert(0, str(ROOT / 'tools'))
    import studio_ui_features
    request = dict(options or {})
    ai_enabled = request.pop('enable_ai_agent', False)
    if not isinstance(ai_enabled, bool):
        raise TypeError('enable_ai_agent must be Boolean.')
    overrides = studio_ui_features.validate_options(config, request)
    active_job = folder / 'active-job.json'
    if active_job.is_file():
        prior = job_status(load_json(active_job)['job_id'], folder)
        if prior['status'] in {'QUEUED', 'RUNNING'}:
            raise ValueError('An Unreal job is still queued or running; wait for a terminal result.')
    tools_dir = ROOT / 'tools'
    if str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    candidate_id = datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ') + '_' + uuid.uuid4().hex[:8]
    candidate_dir = folder / 'candidates' / candidate_id
    old_sequence = config['base_sequence']
    new_sequence = old_sequence + '_STUDIO_' + candidate_id[-8:].upper()
    analysis_path = None
    analysis_report = None
    if ai_enabled:
        analysis_path = candidate_dir.with_suffix('.source-analysis.json')
        analysis_report = _analyze_source(Path(config['csir']), analysis_path)
    ai_options = {'analysis_path': analysis_path} if analysis_path is not None else {}
    if config.get('capture'):
        # The source-only path uses prepared_transfer directly. Avoid loading
        # a second wrapper (and caching its dependencies) when it is unused.
        from studio_candidate import prepare_candidate

        extra = {'transfer_options': overrides} if overrides else {}
        if ai_enabled:
            extra['target_project'] = Path(config['target_project'])
        mapping_copy, session = prepare_candidate(
            Path(config['csir']), Path(config['mapping']), Path(config['capture']),
            new_sequence, candidate_dir,
            skeletal_root_world_lock=config['skeletal_root_world_lock'],
            hierarchy_transfer=bool(config.get('unity_project')),
            **extra, **ai_options,
        )
    else:
        # The existing immutable backend supports source-only preparation.
        # CineTwin parity remains unavailable until a real source capture is supplied.
        for part in ('packages/studio', 'packages/cinetwin', 'integrations/unreal'):
            entry = str(ROOT / part)
            if entry not in sys.path:
                sys.path.insert(0, entry)
        import prepared_transfer
        mapping_copy = candidate_dir.with_suffix('.mapping.json')
        original = load_json(Path(config['mapping']))
        original['sequence_asset_path'] = new_sequence
        original['overwrite_sequence'] = False
        original.update(overrides)
        if config.get('unity_project'):
            # Activate the same source-aware attachment and parent-local
            # preflight for source-only Studio candidates.
            original['enable_cinetwin_hierarchy'] = True
        if config['skeletal_root_world_lock']:
            raise ValueError('Experimental skeletal root world lock requires source CineTwin evidence.')
        mapping_copy.parent.mkdir(parents=True, exist_ok=True)
        with mapping_copy.open('x', encoding='utf-8') as handle:
            json.dump(original, handle, indent=2)
        session = prepared_transfer.prepare(
            config['csir'], mapping_copy, candidate_dir,
            target_project=config['target_project'], **ai_options,
        )
    plan = load_json(candidate_dir / 'transfer-plan.json')
    coverage = load_json(candidate_dir / 'coverage-report.json') if (
        candidate_dir / 'coverage-report.json').is_file() else {}
    dispatch = coverage.get('feature_dispatch') or {}
    actions = plan.get('actions', [])
    action_counts = {}
    for action in actions:
        label = str(action.get('kind') or 'unknown')
        action_counts[label] = action_counts.get(label, 0) + 1
    flags = review_flags(config, action_counts)
    # Inventory the source's complete CED types, including unknown vendor
    # extensions. A generated sequence never implies these were converted.
    import studio_feature_registry
    feature_inventory = studio_feature_registry.audit(load_json(Path(config['csir'])), plan)
    atomic_json(candidate_dir / 'feature-inventory.json', feature_inventory)
    automatic = {'available': False, 'ready': False, 'blockers': [], 'warnings': []}
    if config.get('unity_project'):
        import studio_auto_assets
        namespace = '/Game/CutSceneAI/AutoTransfer/T_' + candidate_id[-8:].upper()
        try:
            immutable_setup = studio_auto_assets.inspect(
                config['csir'], str(mapping_copy), str(candidate_dir / 'transfer-plan.json'),
                config['unity_project'], config['source_scope'], namespace)
            atomic_json(candidate_dir / 'automatic-setup.json', immutable_setup)
            automatic = {**immutable_setup, 'available': True,
                         'blockers': list(immutable_setup['blockers'])}
            if not config.get('source_rights_confirmed'):
                automatic['ready'] = False
                automatic['blockers'].append('Confirm permission to import source Unity assets.')
        except (ValueError, OSError) as error:
            automatic = {'available': True, 'ready': False,
                         'blockers': [str(error)], 'warnings': []}
    info = {'candidate_id': candidate_id, 'candidate_dir': str(candidate_dir),
            'review_flags': flags, 'source_mapping_path': config['mapping'],
            'source_base_sequence': config['base_sequence'],
            'automatic_setup': {'available': automatic.get('available', False),
                                'ready': automatic.get('ready', False),
                                'blockers': automatic.get('blockers', []),
                                'warnings': automatic.get('warnings', []),
                                'planned_imports': len(automatic.get('imports', [])),
                                'planned_actors': len(automatic.get('actors', []))},
            'mapping_copy': str(mapping_copy), 'sequence_path': new_sequence,
            'source_feature_surface_state': coverage.get('source_feature_surface_state', 'NOT_COLLECTED'),
            'source_unresolved_components': (coverage.get('source_feature_surface') or {}).get('unresolved_component_count'),
            'source_snapshot_partial_count': (coverage.get('source_feature_surface') or {}).get('source_snapshot_partial_count', 0),
            'feature_dispatch_summary': {
                'catalog_semantics': dispatch.get('catalog_semantic_count'),
                'catalog_families': dispatch.get('catalog_family_count'),
                'source_occurrences': dispatch.get('source_occurrence_count'),
                'accounted_occurrences': dispatch.get('accounted_occurrence_count'),
                'missing_adapters': dispatch.get('missing_adapter_count'),
                'states': dispatch.get('states', {}),
                'full_conversion_verified': False,
            },
            'adaptive_component_summary': {
                'scanned_source_components': (coverage.get('adaptive_components') or {}).get('source_component_candidates', 0),
                'new_native_actions': (coverage.get('adaptive_components') or {}).get('action_count', 0),
                'status_counts': (coverage.get('adaptive_components') or {}).get('status_counts', {}),
                'decisions': (coverage.get('adaptive_components') or {}).get('decisions', []),
                'fidelity_verified': False,
            },
            'prepared_options': overrides,
            'source_feature_family_counts': feature_inventory['family_counts'],
            'unimplemented_action_kinds': feature_inventory['unimplemented_action_kinds'],
            'ced_preflight': session.get('ced_preflight'),
            'track_coverage': session.get('track_coverage'),
            'engine_generation_executed': False,
            'behavioral_fidelity_established': False, 'source_capture_available': bool(config.get('capture')),
            'action_counts': action_counts, 'action_total': len(actions)}
    if analysis_report is not None:
        import prepared_transfer
        if prepared_transfer.verify(candidate_dir) != session:
            raise ValueError('AI candidate verification differs.')
        info['ai_analysis'] = {
            'status': 'PREPARED_ADVISORY',
            'decision_counts': analysis_report['decision_counts'],
            'active_ced_alerts': analysis_report['ced_preflight']['active_alert_count'],
            'execution_enabled': False,
            'reason': 'Explicit native inspection and candidate-specific approval are required.',
        }
    atomic_json(folder / 'active-candidate.json', info)
    (folder / 'destination-readiness.json').unlink(missing_ok=True)
    (folder / 'active-job.json').unlink(missing_ok=True)
    return info


def _ai_auth_module():
    editor = str(ROOT / 'integrations/unreal')
    if editor not in sys.path:
        sys.path.insert(0, editor)
    import studio_ai_execution_auth as auth

    if Path(auth.__file__).resolve() != (Path(editor) / 'studio_ai_execution_auth.py').resolve():
        raise RuntimeError('AI authorization module belongs to another checkout.')
    return auth


def approve_ai_execution(candidate_id: str, request_id: str, report_sha256: str,
                         folder: Path = WORKSPACE) -> dict[str, Any]:
    """Persist explicit intent for exactly the inspected candidate; do not queue."""
    with LOCK:
        status = ai_native_preflight_status(folder)
        if (status.get('verified') is not True or not request_id
                or status.get('candidate_id') != candidate_id
                or status.get('request_id') != request_id
                or status.get('report_sha256') != report_sha256):
            raise ValueError('Select the current verified native inspection before authorizing.')
        worker = worker_connected(folder)
        auth = _ai_auth_module()
        bound, _, _, _ = auth.binding(
            folder, candidate_id, worker.get('worker_instance_id'), worker.get('worker_source_sha256'))
        if bound['record_sha256']['ai-native-preflight.json'] != report_sha256:
            raise ValueError('Native inspection changed before approval.')
        if any(load_json(path).get('candidate_id') == candidate_id
               for path in (folder / 'jobs').glob('*.json')):
            raise ValueError('This candidate was already submitted; prepare a new candidate.')
        approval = {'kind': 'cutsceneai.studio.ai_execution_authorization',
                    'approval_id': uuid.uuid4().hex, 'approved_at': datetime.now(UTC).isoformat(),
                    'binding': bound}
        atomic_json(folder / auth.APPROVAL_FILE, approval)
        return {'approved': True, 'candidate_id': candidate_id,
                'approval_id': approval['approval_id'], 'execution_queued': False}


def approve_one_click(candidate_id: str, folder: Path = WORKSPACE) -> dict[str, Any]:
    """Persist explicit one-click approval across a page refresh.

    This never queues work; queue_trial still enforces exact current Editor
    identity, target, source hashes and destination readiness on submission.
    """
    active = folder / 'active-candidate.json'
    connected = folder / 'connection.json'
    if not active.is_file() or not connected.is_file():
        raise ValueError('Connect projects and prepare a candidate first.')
    current = load_json(active)
    config = load_json(connected)
    if (not isinstance(candidate_id, str) or
        candidate_id != current.get('candidate_id') or
        not candidate_id.isascii() or
        not candidate_id.replace('_', '').isalnum()):
        raise ValueError('Approval candidate identity is stale or invalid.')
    if current.get('ai_analysis') is not None:
        raise ValueError('AI candidate preparation only; native execution is not enabled.')
    if not config.get('source_rights_confirmed'):
        raise ValueError('Source asset-copy rights must be confirmed.')
    # Approval records intent only. A verified existing target is also valid;
    # queue_trial performs the final import/readiness decision in the editor.
    if (folder / 'active-job.json').exists():
        raise ValueError('A job is already active; inspect it instead of approving a replay.')
    atomic_json(folder / 'one-click-approval.json', {
        'kind': 'cutsceneai.studio.one_click_approval',
        'candidate_id': candidate_id,
        'source_csir': config['csir'],
        'target_project': config['target_project'],
        'target_level': config['level_path'],
        'approved_at': datetime.now(UTC).isoformat(),
    })
    return {'approved': True, 'candidate_id': candidate_id}


def queue_trial(candidate_id: str, folder: Path = WORKSPACE, *, approval_id: str = '') -> dict[str, Any]:
    if not candidate_id.isascii() or not candidate_id.replace('_', '').isalnum():
        raise ValueError('Invalid candidate identity.')
    candidate_dir = (folder / 'candidates' / candidate_id)
    session_path = candidate_dir / 'session.json'
    if not session_path.is_file():
        raise ValueError('Candidate not found.')
    # Reverify complete immutable evidence at submission time.
    for p in (ROOT / 'packages/studio', ROOT / 'packages/cinetwin', ROOT / 'integrations/unreal'):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    import prepared_transfer
    session = prepared_transfer.verify(candidate_dir)
    ai = session.get('ai_analysis') is not None
    if ai and not approval_id:
        raise ValueError('AI candidate native execution is not enabled without explicit authorization.')
    if not ai and approval_id:
        raise ValueError('AI execution authorization cannot be used for a deterministic candidate.')
    config = load_json(folder / 'connection.json')
    config_check(config)
    if session['source']['csir_path'] != config['csir']:
        raise ValueError('Session source differs from active connection.')
    session_capture = session.get('source_capture')
    if (session_capture['path'] if session_capture else '') != (config.get('capture') or ''):
        raise ValueError('Session capture differs from active connection.')
    if session['target']['sequence_asset_path'] == config['base_sequence']:
        raise ValueError('Original Level Sequence path cannot be reused.')
    heartbeat = worker_connected(folder)
    if not heartbeat['connected']:
        raise ValueError('Unreal bridge not connected: open staging project and start the editor companion.')
    if (os.path.normcase(str(heartbeat.get('project') or '')) != os.path.normcase(config['target_project'])
        or (not config.get('auto_create_level') and heartbeat.get('level') != config['level_path'])):
        raise ValueError('Unreal worker is connected to a different project or level.')
    if config.get('unity_project'):
        stale_reason = worker_code_mismatch(heartbeat)
        if stale_reason:
            raise ValueError('Unreal companion update required: ' +
                             companion_upgrade_action(stale_reason))
    ai_authorization = None
    if ai:
        status = ai_native_preflight_status(folder)
        if status.get('verified') is not True or status.get('candidate_id') != candidate_id:
            raise ValueError('Fresh native inspection is required before queuing an AI candidate.')
        auth = _ai_auth_module()
        approval_hash, _, _, _ = auth.validate(
            folder, candidate_id, heartbeat.get('worker_instance_id'),
            heartbeat.get('worker_source_sha256'), approval_id)
        ai_authorization = {'approval_id': approval_id, 'approval_sha256': approval_hash}
        _require_ai_model_memory_ready()
    readiness = destination_readiness(folder)
    candidate_record = folder / 'active-candidate.json'
    auto = load_json(candidate_record).get('automatic_setup') if candidate_record.is_file() else {}
    auto = auto or {}
    automatic_requested = ai or (bool(auto.get('available')) and not readiness.get('ready'))
    if automatic_requested:
        stale_reason = worker_code_mismatch(heartbeat)
        if stale_reason:
            raise ValueError('Automatic import companion is outdated: ' +
                             companion_upgrade_action(stale_reason))
        if not auto.get('ready'):
            raise ValueError('Automatic asset preparation blocked: ' + '; '.join(auto.get('blockers', [])))
        import studio_auto_assets
        stage = candidate_dir / 'automatic-setup.json'
        manifest = studio_auto_assets.verify(stage, config['csir'], session['target']['mapping_path'], candidate_dir / 'transfer-plan.json')
        if not manifest['ready'] or not config.get('source_rights_confirmed'):
            raise ValueError('Automatic asset preparation is not approved and verified.')
        if readiness.get('status') in {'WRONG_TARGET', 'TARGET_EXISTS', 'UPGRADE_COMPANION', 'WAITING_FOR_UNREAL', 'CHECKING', 'INSPECTION_UNAVAILABLE', 'INSPECTION_FAILED'}:
            raise ValueError('Unreal target not safe for automatic setup: ' + str(readiness.get('next_action')))
        if readiness.get('wrong_actor_types') or readiness.get('wrong_asset_types') or readiness.get('duplicate_actors'):
            raise ValueError('Conflicting existing Unreal content; automatic setup refuses to overwrite.')
    if not automatic_requested and not readiness.get('ready'):
        issue = str(readiness.get('next_action') or 'Destination setup is incomplete.')
        missing = len(readiness.get('missing_actors') or [])
        assets = len(readiness.get('missing_assets') or [])
        details = (f' ({missing} missing actors, {assets} missing assets)' if missing or assets else '')
        raise ValueError('Destination not ready' + details + ': ' + issue)
    for old_job in (folder / 'jobs').glob('*.json') if (folder / 'jobs').is_dir() else []:
        if load_json(old_job).get('candidate_id') == candidate_id:
            raise ValueError('This candidate was already submitted; inspect its job instead of replaying it.')
    job_id = uuid.uuid4().hex
    job = {'kind': 'cutsceneai.studio.local_unreal_job', 'schema_version': '0.1.0',
           'job_id': job_id, 'status': 'QUEUED', 'candidate_id': candidate_id,
           'csir': config['csir'], 'capture': config['capture'],
           'mapping': session['target']['mapping_path'],
           'candidate_dir': str(candidate_dir),
           'automatic_setup': automatic_requested,
           'automatic_setup_manifest': str(candidate_dir / 'automatic-setup.json') if automatic_requested else '',
           'sequence_path': session['target']['sequence_asset_path'],
           'expected_project': config['target_project'],
           'expected_level': config['level_path'],
           'create_level': bool(config.get('auto_create_level')),
           'created_at': datetime.now(UTC).isoformat(),
           'generation_status': 'NOT_STARTED', 'fidelity_verified': False}
    if ai:
        # Repeat the resource gate before publishing, then verify authorization
        # freshness again after the bounded local status request.
        _require_ai_model_memory_ready()
        # Repeat the authorization after potentially expensive source manifest verification.
        current_hash, _, _, _ = auth.validate(
            folder, candidate_id, heartbeat.get('worker_instance_id'),
            heartbeat.get('worker_source_sha256'), approval_id)
        if (current_hash != ai_authorization['approval_sha256'] or (folder / 'active-job.json').exists()
                or ai_native_preflight_status(folder).get('verified') is not True):
            raise ValueError('AI execution authorization changed or another job is active.')
        job['ai_authorization'] = ai_authorization
    atomic_json(folder / 'jobs' / (job_id + '.json'), job)
    atomic_json(folder / 'active-job.json', {'job_id': job_id})
    return {'job_id': job_id, 'status': 'QUEUED',
            'message': 'Unreal Editor will execute the prepared trial; fidelity remains unverified.'}


def job_status(job_id: str, folder: Path = WORKSPACE) -> dict[str, Any]:
    if len(job_id) != 32 or not all(c in '0123456789abcdef' for c in job_id):
        raise ValueError('Invalid job id.')
    job_path = folder / 'jobs' / (job_id + '.json')
    if not job_path.is_file():
        raise ValueError('Job not found.')
    job = load_json(job_path)
    result = {key: job.get(key) for key in (
        'job_id', 'candidate_id', 'created_at', 'status', 'generation_status',
        'sequence_path', 'diagnostic_file',
        'receipt_file', 'error', 'fidelity_verified', 'generated_sequence', 'setup_receipt_file', 'setup_status',
        'assets_imported_count', 'actors_created_count', 'bindings_created_count',
        'visual_audit_status', 'visual_audit_error', 'closed_loop_status',
        'closed_loop_report_file', 'closed_loop_error', 'repair_iterations',
        'repair_changes', 'repair_status', 'repair_error',
        'repair_feedback_ready', 'repair_outcome_status', 'repair_outcome_error',
        'sequence_semantics_status', 'sequence_semantics_summary', 'sequence_semantics_error',
        'execution_stage', 'failure_stage')}
    # Read only the exact receipt belonging to this job's candidate.
    # Expose the actionable failed operation without publishing a traceback
    # or allowing a forged job path to read files outside Studio's workspace.
    candidate_id = str(job.get('candidate_id') or '')
    candidate_root = (folder / 'candidates').resolve()
    candidate_dir = (candidate_root / candidate_id).resolve()
    expected = candidate_dir / ('automatic-setup-receipt-' + job_id + '.json')
    recorded = str(job.get('setup_receipt_file') or '')
    if (candidate_id and candidate_dir.is_relative_to(candidate_root)
            and candidate_dir == Path(str(job.get('candidate_dir') or '')).resolve()
            and recorded and Path(recorded).resolve() == expected.resolve()
            and expected.is_file() and expected.stat().st_size <= 1024 * 1024):
        try:
            setup = load_json(expected)
            if setup.get('kind') == 'cutsceneai.studio.automatic_setup_receipt':
                result['setup_failed_step'] = setup.get('failed_step')
                result['setup_recovery'] = setup.get('recovery')
                setup_error = setup.get('error')
                if isinstance(setup_error, dict):
                    result['setup_error'] = setup_error.get('message')
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return result


def propose_ai_repair(job_id: str, folder: Path = WORKSPACE) -> dict[str, Any]:
    """Explicit, read-only model decision against completed immutable feedback."""
    for path in (ROOT, ROOT / 'packages/studio', ROOT / 'packages/cinetwin', ROOT / 'integrations/unreal'):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    import prepared_transfer
    import studio_auto_assets
    from packages.studio.ollama_provider import OllamaProvider
    from packages.studio.repair_feedback import propose
    from packages.studio.transfer_agent import TransferAgent

    def verify(candidate):
        session = prepared_transfer.verify(candidate)
        studio_auto_assets.verify(
            candidate / 'automatic-setup.json', session['source']['csir_path'],
            session['target']['mapping_path'], candidate / 'transfer-plan.json')
        return session

    return propose(folder, job_id, TransferAgent(OllamaProvider()), verify_candidate=verify)


def repair_review_status(job_id: str, folder: Path = WORKSPACE) -> dict[str, Any]:
    """Read saved review state without starting inference or touching Unreal."""
    status = job_status(job_id, folder)
    result = {'job_id': job_id, 'status': 'NOT_AVAILABLE', 'can_request': False,
              'can_prepare': False, 'execution_authorized': False}
    active = folder / 'active-job.json'
    if (not active.is_file() or load_json(active).get('job_id') != job_id
            or status.get('repair_feedback_ready') is not True):
        return result
    job = load_json(folder / 'jobs' / (job_id + '.json'))
    root = (folder / 'candidates').resolve()
    candidate_id = str(job.get('candidate_id') or '')
    candidate = (root / candidate_id).resolve()
    if (not candidate_id.isascii() or not candidate_id.replace('_', '').isalnum()
            or candidate.parent != root or candidate != Path(job['candidate_dir']).resolve()):
        raise ValueError('Unsafe repair review candidate.')
    result['original_level'] = job['expected_level']
    claim = candidate / ('ai-repair-claim-' + job_id + '.json')
    proposal = candidate / ('ai-repair-proposal-' + job_id + '.json')
    attempt = candidate / 'repair-attempt.json'
    if attempt.exists():
        return {**result, 'status': 'ATTEMPT_CONSUMED'}
    if not proposal.is_file():
        return {**result, 'status': 'DECISION_CONSUMED' if claim.exists() else 'NOT_REQUESTED',
                'can_request': not claim.exists()}
    value = load_json(proposal)
    if (not claim.is_file() or value.get('kind') != 'cutsceneai.studio.ai_repair_proposal'
            or value.get('feedback_binding', {}).get('job_id') != job_id
            or value.get('feedback_binding', {}).get('candidate_id') != candidate_id
            or value.get('feedback_sha256') != job.get('closed_loop_report_sha256')
            or value.get('execution_authorized') is not False):
        raise ValueError('Repair review evidence differs.')
    result.update(status='PROPOSAL_SAVED', selected_strategy=value.get('selected_strategy'),
                  decision_status=value.get('decision_status'))
    if value.get('selected_strategy') == 'review_motion_mapping':
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from packages.studio.repair_candidate import parent_evidence

        try:
            # Display eligibility only. Full source and setup replay is mandatory
            # in prepare_ai_repair; no model or editor call is made here.
            parent_evidence(root, job_id, lambda path: load_json(path / 'session.json'))
            result['can_prepare'] = True
        except (ValueError, KeyError, TypeError, OSError) as exc:
            result['reason'] = str(exc)
    return result


def prepare_ai_repair(job_id: str, level: str, folder: Path = WORKSPACE) -> dict[str, Any]:
    """Prepare a distinct repair handoff; normal inspection/approval still required."""
    for path in (ROOT, ROOT / 'packages/studio', ROOT / 'packages/cinetwin', ROOT / 'integrations/unreal'):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    import prepared_transfer
    import studio_auto_assets
    from packages.studio.repair_candidate import prepare as prepare_repair

    config = load_json(folder / 'connection.json')
    if config.get('source_rights_confirmed') is not True:
        raise ValueError('Confirm source asset-copy rights first.')
    fresh_config = config_check({**config, 'level_path': level, 'auto_create_level': False})
    if not (Path(config['target_project']).parent / 'Content' / (level[6:] + '.umap')).is_file():
        raise ValueError('Select a separate saved staging map in the same project.')

    def verify_parent(candidate):
        session = prepared_transfer.verify(candidate)
        if (session['source']['csir_path'] != config['csir']
                or session['target']['project_path'] != config['target_project']
                or not session['source_capture'] or session['source_capture']['path'] != config['capture']):
            raise ValueError('Repair source or target differs from current connection.')
        studio_auto_assets.verify(candidate / 'automatic-setup.json', config['csir'],
                                  session['target']['mapping_path'], candidate / 'transfer-plan.json')
        return session

    child, mapping_path, session, setup = prepare_repair(
        folder, job_id, 'repair_' + uuid.uuid4().hex[:12], level,
        verify_parent=verify_parent, prepare_transfer=prepared_transfer.prepare,
        inspect_setup=studio_auto_assets.inspect)
    if prepared_transfer.verify(child) != session:
        raise ValueError('Repair candidate replay differs.')
    studio_auto_assets.verify(child / 'automatic-setup.json', config['csir'], mapping_path,
                              child / 'transfer-plan.json')
    handoff = load_json(child / 'ai-handoff.json')
    info = {'candidate_id': child.name, 'candidate_dir': str(child), 'mapping_copy': str(mapping_path),
            'sequence_path': session['target']['sequence_asset_path'],
            'action_total': len(load_json(child / 'transfer-plan.json')['actions']),
            'automatic_setup': {'available': True, 'ready': True, 'blockers': [],
                                'warnings': setup['warnings'], 'planned_imports': len(setup['imports']),
                                'planned_actors': len(setup['actors'])},
            'ai_analysis': {'status': 'PREPARED_ADVISORY', 'execution_enabled': False,
                            'decision_counts': handoff['analysis_decision_counts'],
                            'reason': 'Fresh repair candidate requires new native inspection and approval.'},
            'repair_lineage': load_json(mapping_path)['studio_repair_lineage'],
            'engine_generation_executed': False, 'behavioral_fidelity_established': False}
    atomic_json(folder / 'connection.json', fresh_config)
    atomic_json(folder / 'active-candidate.json', info)
    (folder / 'destination-readiness.json').unlink(missing_ok=True)
    (folder / 'active-job.json').unlink(missing_ok=True)
    return info


def repair_outcome_summary(job_id: str, folder: Path = WORKSPACE) -> dict[str, Any]:
    """Read the exact immutable comparison, not a user-selected file."""
    status = job_status(job_id, folder)
    job = load_json(folder / 'jobs' / (job_id + '.json'))
    root = (folder / 'candidates').resolve()
    candidate = (root / str(job['candidate_id'])).resolve()
    path = candidate / ('repair-outcome-' + job_id + '.json')
    if candidate.parent != root or candidate != Path(job['candidate_dir']).resolve():
        raise ValueError('Unsafe repair outcome candidate.')
    if not job.get('repair_outcome_file'):
        return {'available': False, 'status': status.get('repair_outcome_status') or 'NOT_AVAILABLE',
                'fidelity_verified': False}
    if (path.resolve().parent != candidate or Path(job['repair_outcome_file']).resolve() != path.resolve()
            or path.stat().st_size > 8 * 1024 * 1024):
        raise ValueError('Unsafe repair outcome file.')
    raw = path.read_bytes()
    report = json.loads(raw)
    if (hashlib.sha256(raw).hexdigest() != job.get('repair_outcome_sha256')
            or report.get('kind') != 'cutsceneai.studio.repair_outcome'
            or report.get('child_job_id') != job_id
            or report.get('status') != status.get('repair_outcome_status')
            or report.get('fidelity_verified') is not False):
        raise ValueError('Repair outcome identity or evidence changed.')
    return {'available': True, **report}


def diagnostic_summary(job_id: str, folder: Path = WORKSPACE) -> dict[str, Any]:
    job = job_status(job_id, folder)
    path_str = job.get('diagnostic_file')
    if not path_str:
        raise ValueError('No independent CineTwin diagnostic for this job.')
    path = Path(path_str).resolve()
    if not path.is_relative_to((folder / 'candidates').resolve()) or not path.is_file():
        raise ValueError('Diagnostic path outside the prepared workspace.')
    data = load_json(path)
    if data.get('kind') != 'cutsceneai.cinetwin.unreal_world_pose_diagnostic':
        raise ValueError('Unexpected diagnostic report format.')
    return {'source': data.get('source'), 'target': {'sequence_path': data.get('target', {}).get('sequence_path')},
            'status': data.get('status'), 'entities': {
                name: {'actor_max_cm': row.get('actor_world', {}).get('max_absolute_error_cm'),
                       'root_max_cm': row.get('skeletal_root_world', {}).get('max_absolute_error_cm'),
                       'status': row.get('status')}
                for name, row in data.get('entities', {}).items()},
            'limitations': data.get('limitations', [])}


def observation_summary(path_string: str, config: dict[str, Any]) -> dict[str, Any]:
    """Read a user-selected existing CineTwin target capture; never call it parity."""
    source = load_json(Path(config['csir']))
    path = Path(path_string).expanduser().resolve()
    if not path.is_file() or path.suffix.lower() != '.json':
        raise ValueError('Choose an existing CineTwin target observation JSON.')
    if path.stat().st_size > 128 * 1024 * 1024:
        raise ValueError('Observation file is too large (128 MB limit).')
    report = load_json(path)
    if report.get('kind') != 'cinetwin.target_behavior_observation':
        raise ValueError('Not a CineTwin target behavior observation.')
    if report.get('cutscene_id') != source.get('cutscene_id'):
        raise ValueError('Target observation belongs to a different Unity cutscene.')
    import hashlib
    digest = hashlib.sha256(Path(config['csir']).read_bytes()).hexdigest()
    if report.get('source', {}).get('csir_sha256') != digest:
        raise ValueError('Target observation source hash differs from connected CSIR.')
    cov = report.get('coverage') or {}
    samples = report.get('samples') or []
    if not samples or len(samples) != cov.get('sample_count') or not cov.get('full_temporal_coverage'):
        raise ValueError('Target observation sample coverage is incomplete.')
    if cov.get('source_entity_count') != len(source.get('entities') or []):
        raise ValueError('Observation entity scope differs from connected CSIR.')
    import math
    past = -math.inf
    for i, sample in enumerate(samples):
        time = float(sample.get('time_seconds', float('nan')))
        if not math.isfinite(time) or time <= past:
            raise ValueError('Observation times are missing or not increasing.')
        past = time
        if len(sample.get('entities') or []) != cov.get('mapped_entity_count'):
            raise ValueError(f'Observation actor count mismatch at sample {i}.')
        if len(sample.get('skeletal_poses') or []) != cov.get('skeletal_rig_count'):
            raise ValueError(f'Observation skeletal rig count mismatch at sample {i}.')
    # Target motion diagnostics are relative to the first observation, NOT Unity parity.
    first_actor = {e['entity_id']: e['world_transform']['position_m'] for e in samples[0]['entities']}
    first_bones = {(rig['entity_id'], b['bone_name']): b['world_position_m']
                   for rig in samples[0]['skeletal_poses'] for b in rig['bones']}
    actor_motion = {e['actor_label']: 0.0 for e in samples[0]['entities']}
    bone_motion = {rig['entity_id']: 0.0 for rig in samples[0]['skeletal_poses']}
    for sample in samples:
        for e in sample['entities']:
            start = first_actor[e['entity_id']]
            point = e['world_transform']['position_m']
            actor_motion[e['actor_label']] = max(actor_motion[e['actor_label']], math.dist(start, point) * 100)
        for rig in sample['skeletal_poses']:
            rid = rig['entity_id']
            for bone in rig['bones']:
                start = first_bones[(rid, bone['bone_name'])]
                bone_motion[rid] = max(bone_motion[rid], math.dist(start, bone['world_position_m']) * 100)
    actor_motion = {k:round(v,3) for k,v in actor_motion.items()}
    bone_motion = {k:round(v,3) for k,v in bone_motion.items()}
    # Summaries do not infer equivalence with Unity, camera optics or bone retargeting.
    return {'kind': report['kind'], 'cutscene_id': report['cutscene_id'],
            'sequence': report.get('target', {}).get('sequence_asset_path'),
            'sample_count': len(samples),
            'mapped_actor_count': cov.get('mapped_entity_count'),
            'source_entity_count': cov.get('source_entity_count'),
            'skeletal_rig_count': cov.get('skeletal_rig_count'),
            'unmapped_count': len(cov.get('unmapped_source_entities') or []),
            'actor_motion_cm': actor_motion, 'skeletal_bone_motion_cm': bone_motion,
            'fidelity': 'NOT_ESTABLISHED', 'comparison': 'TARGET_ONLY'}


def create_handler(webroot: Path, folder: Path = WORKSPACE):
    tools_dir = str(ROOT / 'tools')
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import studio_project_discovery
    class StudioHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(webroot), **kwargs)

        def end_headers(self):
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            super().end_headers()

        def reply(self, status, obj):
            body = json.dumps(obj, allow_nan=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def permitted(self):
            host = self.headers.get('Host', '').split(':')[0]
            origin = self.headers.get('Origin', '')
            return host in {'localhost', '127.0.0.1'} and (
                not origin or origin in {f'http://localhost:{self.server.server_port}', f'http://127.0.0.1:{self.server.server_port}'})

        def do_GET(self):
            if not self.permitted():
                return self.reply(403, {'error': 'Local origin required.'})
            path = urlparse(self.path).path
            if path == '/api/capabilities':
                import studio_ui_features
                return self.reply(200, studio_ui_features.capabilities())
            if path == '/api/source-surfaces':
                import studio_ui_features
                config_file = folder / 'connection.json'
                return self.reply(
                    200,
                    studio_ui_features.source_surfaces(load_json(config_file))
                    if config_file.is_file() else {
                        'available': False, 'options': [],
                        'reason': 'Connect real projects first.',
                    },
                )
            if path == '/api/verification':
                import studio_ui_features
                active_file = folder / 'active-job.json'
                if not active_file.is_file():
                    return self.reply(200, {
                        'available': False, 'persistence': None,
                        'hierarchy': None, 'visual': None,
                        'fidelity_verified': False,
                    })
                active = load_json(active_file)
                job_file = folder / 'jobs' / (str(active['job_id']) + '.json')
                return self.reply(
                    200, studio_ui_features.verification(folder, active, load_json(job_file))
                )
            if path == '/api/ai-model-memory':
                return self.reply(200, ai_model_memory_status())
            if path == '/api/ai-native-preflight':
                with LOCK:
                    return self.reply(200, ai_native_preflight_status(folder))
            if path == '/api/status':
                cfg = folder / 'connection.json'
                return self.reply(200, {'service': 'CutSceneAI Studio Local Companion',
                                        'repo_root': str(ROOT), 'workspace': str(folder.resolve()), 'token': TOKEN, 'connected': cfg.is_file(),
                                        'connection': load_json(cfg) if cfg.is_file() else None,
                                        'unreal_worker': worker_connected(folder),
                                        'destination_readiness': destination_readiness(folder),
                                        'candidate': load_json(folder / 'active-candidate.json') if (folder / 'active-candidate.json').is_file() else None,
                                        'active_job': load_json(folder / 'active-job.json').get('job_id') if (folder / 'active-job.json').is_file() else None,
                                        'one_click_approval': load_json(folder / 'one-click-approval.json') if (folder / 'one-click-approval.json').is_file() else None,
                                        'observation': load_json(folder / 'attached-observation.json') if (folder / 'attached-observation.json').is_file() else None,
                                        'fidelity_verified': False})
            if path.startswith('/api/jobs/'):
                try:
                    return self.reply(200, job_status(path.rsplit('/', 1)[-1], folder))
                except (ValueError, TypeError) as e:
                    return self.reply(404, {'error': str(e)})
            if path.startswith('/api/repair-review/'):
                try:
                    with LOCK:
                        result = repair_review_status(path.rsplit('/', 1)[-1], folder)
                    return self.reply(200, result)
                except (ValueError, TypeError, KeyError, OSError) as e:
                    return self.reply(409, {'error': str(e)})
            if path.startswith('/api/repair-outcome/'):
                try:
                    return self.reply(200, repair_outcome_summary(path.rsplit('/', 1)[-1], folder))
                except (ValueError, TypeError, KeyError, OSError) as e:
                    return self.reply(409, {'error': str(e)})
            if path.startswith('/api/diagnostic/'):
                try:
                    return self.reply(200, diagnostic_summary(path.rsplit('/', 1)[-1], folder))
                except (ValueError, TypeError) as e:
                    return self.reply(404, {'error': str(e)})
            if path == '/api/closed-loop':
                active_path = folder / 'active-job.json'
                if not active_path.is_file():
                    return self.reply(200, {'available': False, 'status': 'NOT_GENERATED'})
                current_job = load_json(active_path)
                job = load_json(folder / 'jobs' / (current_job['job_id'] + '.json'))
                candidate = Path(job.get('candidate_dir') or '').resolve()
                if not candidate.is_relative_to((folder / 'candidates').resolve()):
                    return self.reply(409, {'error': 'Unsafe candidate path.'})
                report = candidate / ('closed-loop-evaluation-' + current_job['job_id'] + '.json')
                if not report.is_file():
                    return self.reply(200, {'available': False, 'status': 'EVIDENCE_INCOMPLETE'})
                data = load_json(report)
                if data.get('kind') != 'cutsceneai.studio.closed_loop_evaluation':
                    return self.reply(409, {'error': 'Unexpected feedback report type.'})
                return self.reply(200, {'available': True, **data})
            if path == '/api/cutscenes':
                cfg = folder / 'connection.json'
                if not cfg.is_file():
                    return self.reply(409, {'error': 'Connect real inputs first.'})
                data = load_json(Path(load_json(cfg)['csir']))
                return self.reply(200, {'cutscenes': [{
                    'name': data.get('name') or data.get('title') or Path(load_json(cfg)['csir']).stem,
                    'cutscene_id': data.get('cutscene_id'),
                    'tracks': len(data.get('tracks', [])),
                    'entities': len(data.get('entities', [])),
                    'source': 'EXPORTED_CSIR'}]})
            return super().do_GET()

        def do_POST(self):
            # Consume only a bounded, correctly framed request before sending
            # a rejection. Closing a Windows socket with unread request bytes
            # can reset the connection before the client receives HTTP 403.
            # Untrusted bodies are never decoded or dispatched before authorization.
            authorized = self.permitted() and self.headers.get('X-CSAI-Token') == TOKEN
            lengths = self.headers.get_all('Content-Length', [])
            size_str = lengths[0] if lengths else '0'
            if self.headers.get('Transfer-Encoding') is not None or len(lengths) > 1:
                return self.reply(400, {'error': 'Unsupported request framing.'})
            if (not size_str.isascii() or not size_str.isdigit()
                    or len(size_str) > len(str(MAX_BODY)) or int(size_str) > MAX_BODY):
                return self.reply(413, {'error': 'Request too large.'})
            size = int(size_str)
            previous_timeout = self.connection.gettimeout()
            self.connection.settimeout(5.0)
            try:
                raw = self.rfile.read(size)
            except TimeoutError:
                return self.reply(408, {'error': 'Request body timed out.'})
            except OSError:
                return self.reply(400, {'error': 'Request body could not be read.'})
            finally:
                self.connection.settimeout(previous_timeout)
            if len(raw) != size:
                return self.reply(400, {'error': 'Incomplete request body.'})
            if not authorized:
                return self.reply(403, {'error': 'Local session token required.'})
            try:
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise TypeError('Expected JSON request object.')
                route = urlparse(self.path).path
                with LOCK:
                    if route == '/api/pick-folder':
                        selected = studio_project_discovery.browse_project_folder(str(data.get('kind') or ''))
                        result = {'path': selected, 'cancelled': not bool(selected)}
                    elif route == '/api/discover':
                        result = studio_project_discovery.discover(
                            str(data.get('unity_folder') or ''),
                            str(data.get('unreal_folder') or ''),
                            worker=worker_connected(folder),
                            unreal_project=str(data.get('unreal_project') or ''))
                    elif route in {'/api/connect', '/api/connect-projects'}:
                        active_job_file = folder / 'active-job.json'
                        if active_job_file.is_file():
                            prior = job_status(load_json(active_job_file)['job_id'], folder)
                            if prior['status'] in {'QUEUED', 'RUNNING'}:
                                raise ValueError('Cannot change connections while an Unreal job is queued or running.')
                        if route == '/api/connect-projects':
                            fields = studio_project_discovery.build_connection(
                                str(data.get('unity_folder') or ''),
                                str(data.get('unreal_folder') or ''),
                                str(data.get('csir') or ''), str(data.get('level') or ''),
                                workspace=folder, worker=worker_connected(folder),
                                unreal_project=str(data.get('unreal_project') or ''),
                                source_rights_confirmed=bool(data.get('source_rights_confirmed')))
                        else:
                            fields = data
                        result = config_check(fields)
                        atomic_json(folder / 'connection.json', result)
                        for name in ('active-candidate.json', 'active-job.json', 'attached-observation.json', 'destination-readiness.json', 'one-click-approval.json'):
                            (folder / name).unlink(missing_ok=True)
                    elif route == '/api/prepare':
                        result = prepare(folder, data)
                    elif route == '/api/ai-native-preflight':
                        result = request_ai_native_preflight(str(data.get('candidate_id', '')), folder)
                    elif route == '/api/propose-ai-repair':
                        result = propose_ai_repair(str(data.get('job_id', '')), folder)
                    elif route == '/api/prepare-ai-repair':
                        result = prepare_ai_repair(str(data.get('job_id', '')), str(data.get('level', '')), folder)
                    elif route == '/api/approve-ai-execution':
                        result = approve_ai_execution(str(data.get('candidate_id', '')),
                                                      str(data.get('request_id', '')),
                                                      str(data.get('report_sha256', '')), folder)
                    elif route == '/api/approve-one-click':
                        result = approve_one_click(
                            str(data.get('candidate_id', '')), folder)
                    elif route == '/api/execute':
                        result = queue_trial(str(data.get('candidate_id', '')), folder,
                                             approval_id=str(data.get('approval_id', '')))
                    elif route == '/api/observation':
                        cfg = folder / 'connection.json'
                        if not cfg.is_file():
                            raise ValueError('Connect a source cutscene first.')
                        summary = observation_summary(str(data.get('path', '')), load_json(cfg))
                        atomic_json(folder / 'attached-observation.json', summary)
                        result = summary
                    else:
                        return self.reply(404, {'error': 'Unknown route.'})
                return self.reply(200, result)
            except (ValueError, TypeError, KeyError, OSError, RuntimeError, ImportError) as e:
                return self.reply(422, {'error': str(e)})

    return StudioHandler


def main(argv=None) -> int:
    global ROOT, WORKSPACE
    parser = argparse.ArgumentParser(description='CutSceneAI Studio localhost-only editor companion API')
    parser.add_argument('--repo', type=Path, default=ROOT, help='Repository root containing tools/studio_candidate.py')
    parser.add_argument('--web', type=Path, default=ROOT / 'apps/studio-web')
    parser.add_argument('--workspace', type=Path, default=WORKSPACE)
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args(argv)
    ROOT = args.repo.resolve()
    WORKSPACE = args.workspace.resolve()
    if not (ROOT / 'tools/studio_candidate.py').is_file():
        parser.error('Repository must contain tools/studio_candidate.py.')
    if not (args.web / 'index.html').is_file():
        parser.error('Web UI directory is missing index.html.')
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    package_dir = str(ROOT / 'packages/studio')
    if package_dir not in sys.path:
        sys.path.insert(0, package_dir)
    handler = create_handler(args.web.resolve(), WORKSPACE)
    server = ThreadingHTTPServer(('127.0.0.1', args.port), handler)
    print(f'CutSceneAI Studio: http://127.0.0.1:{args.port}')
    print('Only localhost is accessible. Close with Ctrl+C.')
    try:
        server.serve_forever(poll_interval=.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
