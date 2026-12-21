
import os
import re
import uuid
import time
import socket
import ipaddress
import tempfile
import subprocess

from pathlib import Path
from urllib.parse import urlparse

import requests
import imageio_ffmpeg

from flask import Flask, request, jsonify, send_file, url_for
from flask_cors import CORS
from werkzeug.middleware.proxy_fix import ProxyFix


# -----------------------------
# APP CONFIGURATION
# -----------------------------

app = Flask(__name__)

app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)

CORS(app, resources={r"/api/*": {"origins": "*"}})

MAX_DOWNLOAD_BYTES = 150 * 1024 * 1024  # 150 MB
DOWNLOAD_TIMEOUT = (15, 30)
CONVERSION_TIMEOUT = 240
FILE_EXPIRY_SECONDS = 2 * 60 * 60  # 2 hours

OUTPUT_DIR = Path(tempfile.gettempdir()) / "videodown"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()


# -----------------------------
# APPROVED HOSTS
# -----------------------------

def get_allowed_hosts():
    raw = os.environ.get("ALLOWED_MEDIA_HOSTS", "")

    return {
        host.strip().lower().rstrip(".")
        for host in raw.split(",")
        if host.strip()
    }


def validate_media_url(url):
    try:
        parsed = urlparse(url)

        if parsed.scheme not in ("http", "https"):
            raise ValueError("Only HTTP and HTTPS URLs are allowed.")

        if not parsed.hostname:
            raise ValueError("Invalid media URL.")

        if parsed.username or parsed.password:
            raise ValueError("URLs containing login credentials are not allowed.")

        if parsed.port not in (None, 80, 443):
            raise ValueError("This URL port is not allowed.")

        hostname = parsed.hostname.lower().rstrip(".")

        allowed_hosts = get_allowed_hosts()

        if not allowed_hosts:
            raise ValueError(
                "Server has no approved media domains configured."
            )

        approved = any(
            hostname == host or hostname.endswith("." + host)
            for host in allowed_hosts
        )

        if not approved:
            raise ValueError(
                "This media host is not authorized by the server."
            )

        # Reject private, loopback and reserved IP addresses.
        addresses = socket.getaddrinfo(
            hostname,
            parsed.port or (443 if parsed.scheme == "https" else 80),
            type=socket.SOCK_STREAM
        )

        if not addresses:
            raise ValueError("Could not resolve media host.")

        for address in addresses:
            ip = ipaddress.ip_address(address[4][0])

            if not ip.is_global:
                raise ValueError("Private network addresses are not allowed.")

        return parsed

    except ValueError:
        raise

    except Exception:
        raise ValueError("Could not validate the media URL.")


# -----------------------------
# DOWNLOAD SOURCE MEDIA
# -----------------------------

def download_source(url, destination):

    validate_media_url(url)

    # Do not follow redirects to unapproved hosts.
    with requests.get(
        url,
        stream=True,
        timeout=DOWNLOAD_TIMEOUT,
        allow_redirects=False
    ) as response:

        if response.status_code in (301, 302, 303, 307, 308):
            raise ValueError(
                "Redirects are not supported. Use the direct media URL."
            )

        response.raise_for_status()

        content_length = response.headers.get("Content-Length")

        if content_length:
            if int(content_length) > MAX_DOWNLOAD_BYTES:
                raise ValueError("Media file is larger than 150 MB.")

        total = 0

        with open(destination, "wb") as file:
            for chunk in response.iter_content(chunk_size=1024 * 1024):

                if not chunk:
                    continue

                total += len(chunk)

                if total > MAX_DOWNLOAD_BYTES:
                    raise ValueError("Media file exceeded the 150 MB limit.")

                file.write(chunk)

        if total == 0:
            raise ValueError("The media source is empty.")


# -----------------------------
# CONVERT USING FFMPEG
# -----------------------------

def convert_media(input_file, output_file, file_format):

    common = [
        FFMPEG,
        "-nostdin",
        "-hide_banner",
        "-loglevel", "error",
        "-y",
        "-i", str(input_file)
    ]

    if file_format == "mp3":

        command = common + [
            "-map", "0:a:0",
            "-vn",
            "-codec:a", "libmp3lame",
            "-q:a", "2",
            str(output_file)
        ]

    elif file_format == "mp4":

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
            str(output_file)
        ]

    else:
        raise ValueError("Unsupported output format.")

    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=CONVERSION_TIMEOUT
    )

    if result.returncode != 0:
        error = result.stderr[-1500:] if result.stderr else ""

        print("FFmpeg error:", error)

        raise ValueError(
            "FFmpeg could not convert this media. "
            "Check that the source contains the required audio or video stream."
        )

    if not output_file.exists() or output_file.stat().st_size == 0:
        raise ValueError("Conversion did not produce a valid file.")


# -----------------------------
# CLEAN OLD DOWNLOADS
# -----------------------------

def cleanup_old_files():

    now = time.time()

    for file in OUTPUT_DIR.iterdir():

        try:
            if (
                file.is_file()
                and now - file.stat().st_mtime > FILE_EXPIRY_SECONDS
            ):
                file.unlink()

        except OSError:
            pass


# -----------------------------
# HOME ROUTE
# -----------------------------

@app.route("/")
def home():
    return "VIDEODOWN Backend is Running!"


# -----------------------------
# HEALTH CHECK
# -----------------------------

@app.route("/api/health")
def health():
    return jsonify({
        "status": "online",
        "service": "VIDEODOWN",
        "ffmpeg": "ready"
    })


# -----------------------------
# CONVERSION API
# -----------------------------

@app.route("/api/convert", methods=["POST"])
def convert():

    cleanup_old_files()

    data = request.get_json(silent=True) or {}

    url = str(data.get("url", "")).strip()
    file_format = str(data.get("format", "")).lower().strip()

    if not url:
        return jsonify({"error": "Please provide a media URL."}), 400

    if file_format not in ("mp3", "mp4"):
        return jsonify({"error": "Select MP3 or MP4 format."}), 400

    input_file = None
    output_file = None

    try:

        # Validate URL and authorized domain.
        validate_media_url(url)

        job_id = uuid.uuid4().hex

        input_file = OUTPUT_DIR / f"{job_id}.input"
        output_file = OUTPUT_DIR / f"{job_id}.{file_format}"

        # Download original authorized media.
        download_source(url, input_file)

        # Perform actual conversion.
        convert_media(input_file, output_file, file_format)

        download_url = url_for(
            "download_file",
            filename=output_file.name,
            _external=True
        )

        return jsonify({
            "success": True,
            "message": "Conversion completed successfully.",
            "format": file_format,
            "download_url": download_url
        })

    except subprocess.TimeoutExpired:

        return jsonify({
            "error": "Conversion took too long. Try a smaller media file."
        }), 408

    except requests.RequestException:

        return jsonify({
            "error": "Could not download the source media."
        }), 400

    except ValueError as error:

        return jsonify({
            "error": str(error)
        }), 400

    except Exception as error:

        print("Conversion error:", repr(error))

        return jsonify({
            "error": "An internal conversion error occurred."
        }), 500

    finally:

        if input_file and input_file.exists():
            input_file.unlink(missing_ok=True)

        if output_file and output_file.exists():
            # Keep successful output for the download endpoint.
            pass


# -----------------------------
# DOWNLOAD CONVERTED FILE
# -----------------------------

@app.route("/api/download/<filename>", methods=["GET"])
def download_file(filename):

    # Only accept UUID-generated output filenames.
    if not re.fullmatch(
        r"[a-f0-9]{32}\.(mp3|mp4)",
        filename
    ):
        return jsonify({"error": "Invalid download filename."}), 400

    file_path = OUTPUT_DIR / filename

    if not file_path.is_file():
        return jsonify({
            "error": "File not found or download has expired."
        }), 404

    return send_file(
        file_path,
        as_attachment=True,
        download_name=filename,
        mimetype=(
            "audio/mpeg" if filename.endswith(".mp3")
            else "video/mp4"
        )
    )


# -----------------------------
# START SERVER
# -----------------------------

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000))
    )
