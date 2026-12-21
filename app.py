
import os
import re
import time
import uuid
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import imageio_ffmpeg
from flask import Flask, request, jsonify, send_file, url_for
from flask_cors import CORS
from werkzeug.utils import secure_filename
from werkzeug.middleware.proxy_fix import ProxyFix

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)

CORS(app)

# Maximum upload size: 150 MB
app.config["MAX_CONTENT_LENGTH"] = 150 * 1024 * 1024

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

OUTPUT_DIR = Path(tempfile.gettempdir()) / "videodown"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

EXPIRY_SECONDS = 2 * 60 * 60
CONVERSION_TIMEOUT = 240

ALLOWED_EXTENSIONS = {
    "mp4", "mov", "mkv", "webm", "avi", "m4v"
}


def cleanup_files():
    now = time.time()

    for file in OUTPUT_DIR.iterdir():
        try:
            if file.is_file() and now - file.stat().st_mtime > EXPIRY_SECONDS:
                file.unlink()
        except OSError:
            pass


def valid_youtube_url(url):
    try:
        parsed = urlparse(url.strip())
        host = (parsed.hostname or "").lower()

        allowed = {
            "youtube.com",
            "www.youtube.com",
            "m.youtube.com",
            "youtu.be",
            "www.youtu.be"
        }

        if parsed.scheme not in ("http", "https"):
            return False

        if host not in allowed:
            return False

        if host.endswith("youtu.be"):
            return bool(parsed.path.strip("/"))

        return (
            parsed.path == "/watch" and bool(parsed.query)
        ) or parsed.path.startswith("/shorts/") or parsed.path.startswith("/embed/")

    except Exception:
        return False


@app.route("/")
def home():
    return "VIDEODOWN Backend is Running!"


@app.route("/api/health")
def health():
    return jsonify({
        "status": "online",
        "service": "VIDEODOWN",
        "ffmpeg": "ready"
    })


# YouTube URL recognition only. No video extraction.
@app.route("/api/validate-youtube", methods=["POST"])
def validate_youtube():
    data = request.get_json(silent=True) or {}
    url = str(data.get("url", "")).strip()

    if not valid_youtube_url(url):
        return jsonify({
            "valid": False,
            "error": "Please enter a valid YouTube video or Shorts URL."
        }), 400

    return jsonify({
        "valid": True,
        "message": "YouTube URL recognized. For conversion, upload a video file you own or have permission to use.",
        "conversion_method": "upload"
    })


# Upload an authorized video and convert it.
@app.route("/api/upload-convert", methods=["POST"])
def upload_convert():
    cleanup_files()

    uploaded = request.files.get("file")
    output_format = request.form.get("format", "").lower().strip()

    if not uploaded or not uploaded.filename:
        return jsonify({"error": "Please select a video file."}), 400

    if output_format not in ("mp3", "mp4"):
        return jsonify({"error": "Choose MP3 or MP4."}), 400

    original_name = secure_filename(uploaded.filename)
    extension = Path(original_name).suffix.lower().lstrip(".")

    if extension not in ALLOWED_EXTENSIONS:
        return jsonify({
            "error": "Unsupported file. Use MP4, MOV, MKV, WebM, AVI or M4V."
        }), 400

    job_id = uuid.uuid4().hex
    input_path = OUTPUT_DIR / f"{job_id}.input"
    output_path = OUTPUT_DIR / f"{job_id}.{output_format}"

    try:
        uploaded.save(input_path)

        if not input_path.exists() or input_path.stat().st_size == 0:
            raise ValueError("Uploaded file is empty.")

        if input_path.stat().st_size > 150 * 1024 * 1024:
            raise ValueError("Maximum upload size is 150 MB.")

        common = [
            FFMPEG,
            "-nostdin",
            "-hide_banner",
            "-loglevel", "error",
            "-y",
            "-i", str(input_path)
        ]

        if output_format == "mp3":
            command = common + [
                "-map", "0:a:0",
                "-vn",
                "-codec:a", "libmp3lame",
                "-q:a", "2",
                str(output_path)
            ]
        else:
            command = common + [
                "-map", "0:v:0",
                "-map", "0:a?",
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "23",
                "-pix_fmt", "yuv420p",
                "-c:a", "aac",
                "-b:a", "128k",
                "-movflags", "+faststart",
                str(output_path)
            ]

        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=CONVERSION_TIMEOUT
        )

        if result.returncode != 0:
            print("FFmpeg:", result.stderr[-2000:])
            raise ValueError(
                "Conversion failed. Check that your video has a valid "
                "audio stream for MP3 or video stream for MP4."
            )

        if not output_path.exists() or output_path.stat().st_size == 0:
            raise ValueError("Conversion did not create an output file.")

        download_url = url_for(
            "download_file",
            filename=output_path.name,
            _external=True
        )

        return jsonify({
            "success": True,
            "message": "Conversion completed!",
            "format": output_format,
            "download_url": download_url
        })

    except subprocess.TimeoutExpired:
        return jsonify({
            "error": "Conversion timed out. Try a smaller video."
        }), 408

    except ValueError as error:
        return jsonify({"error": str(error)}), 400

    except Exception as error:
        print("Upload conversion error:", repr(error))
        return jsonify({
            "error": "An internal conversion error occurred."
        }), 500

    finally:
        if input_path.exists():
            input_path.unlink(missing_ok=True)


@app.route("/api/download/<filename>", methods=["GET"])
def download_file(filename):
    if not re.fullmatch(r"[a-f0-9]{32}\.(mp3|mp4)", filename):
        return jsonify({"error": "Invalid filename."}), 400

    path = OUTPUT_DIR / filename

    if not path.is_file():
        return jsonify({
            "error": "File not found or expired. Please convert again."
        }), 404

    return send_file(
        path,
        as_attachment=True,
        download_name=filename,
        mimetype="audio/mpeg" if filename.endswith(".mp3") else "video/mp4"
    )


@app.errorhandler(413)
def file_too_large(error):
    return jsonify({"error": "File is too large. Maximum size is 150 MB."}), 413


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000))
    )
