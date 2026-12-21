
from flask import Flask, request, jsonify
from flask_cors import CORS
import os
import requests
from urllib.parse import urlparse

app = Flask(__name__)

CORS(app, resources={r"/api/*": {"origins": "*"}})

@app.route("/")
def home():
    return "VIDEODOWN Backend is Running!"

@app.route("/api/convert", methods=["POST"])
def convert():
    data = request.get_json(silent=True) or {}

    url = data.get("url", "").strip()
    file_format = data.get("format", "").lower()

    if file_format not in ["mp3", "mp4"]:
        return jsonify({"error": "Choose MP3 or MP4."}), 400

    try:
        parsed = urlparse(url)

        if parsed.scheme not in ["http", "https"] or not parsed.hostname:
            return jsonify({"error": "Invalid media URL."}), 400

        # Only allow direct media files from explicitly approved hosts.
        allowed_hosts = [
            host.strip().lower()
            for host in os.getenv("ALLOWED_MEDIA_HOSTS", "").split(",")
            if host.strip()
        ]

        hostname = (parsed.hostname or "").lower()

        if not allowed_hosts or not any(
            hostname == host or hostname.endswith("." + host)
            for host in allowed_hosts
        ):
            return jsonify({
                "error": "This media host is not authorized by the server."
            }), 403

        # Prevent local/private network access.
        import ipaddress
        import socket

        addresses = socket.getaddrinfo(hostname, None)

        for address in addresses:
            ip = ipaddress.ip_address(address[4][0])
            if not ip.is_global:
                return jsonify({"error": "Private network URLs are not allowed."}), 403

        response = requests.get(
            url,
            stream=True,
            timeout=15,
            headers={"Range": "bytes=0-0"}
        )

        response.raise_for_status()

        content_type = response.headers.get("Content-Type", "").lower()
        response.close()

        if not content_type.startswith(("audio/", "video/")):
            return jsonify({
                "error": "URL does not point to a supported audio or video file."
            }), 400

        if file_format == "mp3" and not content_type.startswith("audio/"):
            return jsonify({
                "error": "Please provide an audio source for MP3 output."
            }), 400

        if file_format == "mp4" and not content_type.startswith("video/"):
            return jsonify({
                "error": "Please provide a video source for MP4 output."
            }), 400

        # This first backend version supports direct downloads,
        # not transcoding between formats.
        return jsonify({
            "download_url": url,
            "message": "Authorized media source validated."
        })

    except Exception:
        return jsonify({"error": "Could not validate this media URL."}), 400


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
