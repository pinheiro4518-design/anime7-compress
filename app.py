"""
API de compressão de vídeo do anime7 — reduz episódios pro tamanho-alvo (padrão 99MB)
com a máxima qualidade visual possível, usando FFmpeg + H.265.

POST /api/compress        (multipart: video=<arquivo>, target_size=<MB, opcional>)
                           -> { job_id, status, original_size_mb }
GET  /api/status/<job_id> -> status do job (queued | processing | completed | failed)
GET  /api/download/<job_id> -> baixa o vídeo comprimido, quando completed

Protegida por uma chave de API simples (header X-Api-Key) — só o site deve chamar isso,
não é uma API pública.
"""

import os
import subprocess
import threading
import uuid
from pathlib import Path

from flask import Flask, request, jsonify, send_from_directory

app = Flask(__name__)

BASE_DIR = Path(__file__).parent
UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "outputs"
UPLOAD_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)

API_KEY = os.environ.get("COMPRESS_API_KEY", "")
MAX_UPLOAD_MB = 500
FFMPEG_TIMEOUT_SECONDS = 60 * 60  # 1h — dá folga pro preset "slow" em vídeos longos

jobs: dict[str, dict] = {}  # job_id -> {status, ...}


def require_api_key():
    if not API_KEY:
        return  # sem chave configurada = protegido só pela obscuridade da URL (dev/teste)
    if request.headers.get("X-Api-Key") != API_KEY:
        return jsonify({"error": "Chave de API inválida ou ausente."}), 401


def probe_duration_seconds(filepath: Path) -> float:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(filepath),
        ],
        capture_output=True, text=True, check=True,
    )
    return float(result.stdout.strip())


def calculate_video_bitrate_kbps(duration_s: float, target_mb: float, audio_kbps: int = 128) -> tuple[int, float]:
    """
    Calcula o bitrate de vídeo (kbps) pra caber no tamanho-alvo, com 5% de margem de
    segurança. Se o resultado for baixo demais (< 500 kbps — perceptivelmente ruim em
    H.265), aumenta o target_size em vez de aceitar um bitrate que arruinaria a
    qualidade; devolve também o target_mb final usado (pode ter sido ajustado).
    """
    MIN_VIDEO_KBPS = 500
    while True:
        total_kbps = (target_mb * 8192 * 0.95) / duration_s
        video_kbps = total_kbps - audio_kbps
        if video_kbps >= MIN_VIDEO_KBPS or target_mb >= 300:
            return max(int(video_kbps), 300), target_mb
        target_mb += 10  # ainda baixo: sobe o teto em passos de 10MB até ficar aceitável


def run_ffmpeg(args: list[str]) -> None:
    subprocess.run(args, check=True, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT_SECONDS)


X265_PARAMS = "aq-mode=3:no-sao=1"


def compress_job(job_id: str, input_path: Path, target_mb: float) -> None:
    jobs[job_id]["status"] = "processing"
    output_path = OUTPUT_DIR / f"{job_id}.mp4"
    passlog_prefix = str(OUTPUT_DIR / f"{job_id}-2pass")

    try:
        duration = probe_duration_seconds(input_path)
        video_kbps, used_target_mb = calculate_video_bitrate_kbps(duration, target_mb)

        base = [
            "ffmpeg", "-y", "-i", str(input_path),
            "-c:v", "libx265",
            "-preset", "slow",
            "-colorspace", "bt709",
            "-c:a", "aac", "-b:a", "128k",
        ]

        # Vídeos curtos (< 2min) não ganham muito com two-pass — CRF fixo já entrega
        # qualidade consistente e é mais simples/rápido.
        use_crf = duration < 120
        if use_crf:
            run_ffmpeg(base + [
                "-crf", "18",
                "-x265-params", X265_PARAMS,
                str(output_path),
            ])
        else:
            run_ffmpeg(base + [
                "-b:v", f"{video_kbps}k",
                "-x265-params", f"pass=1:{X265_PARAMS}:stats={passlog_prefix}.log",
                "-an", "-f", "mp4", os.devnull,
            ])
            run_ffmpeg(base + [
                "-b:v", f"{video_kbps}k",
                "-x265-params", f"pass=2:{X265_PARAMS}:stats={passlog_prefix}.log",
                str(output_path),
            ])

        original_size_mb = input_path.stat().st_size / (1024 * 1024)
        final_size_mb = output_path.stat().st_size / (1024 * 1024)

        jobs[job_id].update({
            "status": "completed",
            "original_size_mb": round(original_size_mb, 1),
            "final_size_mb": round(final_size_mb, 1),
            "reduction_percentage": round((1 - final_size_mb / original_size_mb) * 100, 1),
            "video_bitrate_kbps": video_kbps,
            "duration_seconds": round(duration, 1),
            "target_size_mb_used": used_target_mb,
            "encoding_mode": "crf18" if use_crf else "two-pass",
            "download_url": f"/api/download/{job_id}",
        })
    except subprocess.CalledProcessError as e:
        jobs[job_id].update({"status": "failed", "error": "Falha no FFmpeg: " + (e.stderr or str(e))[-2000:]})
    except Exception as e:
        jobs[job_id].update({"status": "failed", "error": str(e)})
    finally:
        if input_path.exists():
            input_path.unlink()
        for leftover in OUTPUT_DIR.glob(f"{job_id}-2pass*"):
            leftover.unlink(missing_ok=True)


@app.route("/api/health", methods=["GET"])
def health():
    return jsonify({"ok": True})


@app.route("/api/compress", methods=["POST"])
def compress():
    auth_error = require_api_key()
    if auth_error:
        return auth_error

    if "video" not in request.files:
        return jsonify({"error": "Envie o arquivo no campo 'video'."}), 400

    file = request.files["video"]
    if not file.filename:
        return jsonify({"error": "Arquivo vazio."}), 400

    try:
        target_mb = float(request.form.get("target_size", 99))
    except ValueError:
        return jsonify({"error": "target_size inválido."}), 400

    job_id = str(uuid.uuid4())
    ext = Path(file.filename).suffix or ".mp4"
    input_path = UPLOAD_DIR / f"{job_id}{ext}"
    file.save(input_path)

    size_mb = input_path.stat().st_size / (1024 * 1024)
    if size_mb > MAX_UPLOAD_MB:
        input_path.unlink()
        return jsonify({"error": f"Arquivo muito grande (máx. {MAX_UPLOAD_MB}MB)."}), 400

    jobs[job_id] = {"status": "queued", "original_size_mb": round(size_mb, 1)}
    threading.Thread(target=compress_job, args=(job_id, input_path, target_mb), daemon=True).start()

    return jsonify({
        "job_id": job_id,
        "status": "processing",
        "message": f"Compressão iniciada. Consulte /api/status/{job_id}",
        "original_size_mb": round(size_mb, 1),
    }), 202


@app.route("/api/status/<job_id>", methods=["GET"])
def status(job_id):
    auth_error = require_api_key()
    if auth_error:
        return auth_error
    job = jobs.get(job_id)
    if not job:
        return jsonify({"error": "Job não encontrado."}), 404
    return jsonify({"job_id": job_id, **job})


@app.route("/api/download/<job_id>", methods=["GET"])
def download(job_id):
    job = jobs.get(job_id)
    if not job or job.get("status") != "completed":
        return jsonify({"error": "Vídeo ainda não está pronto."}), 404
    return send_from_directory(OUTPUT_DIR, f"{job_id}.mp4", as_attachment=True, download_name=f"{job_id}.mp4")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
