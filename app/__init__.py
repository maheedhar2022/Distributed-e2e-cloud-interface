import logging
import hmac
import time
import uuid
from flask import Flask, g, jsonify, redirect, render_template, request, session, url_for

from app.config import Settings, get_settings
from app.logging_config import configure_logging
from app.routes.api import api_bp
from app.services.aws_clients import AWSClientBundle
from app.services.ddb_service import DynamoDBRepository
from app.services.s3_service import S3ArchiveService
from app.services.sns_service import SNSAlertService

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> Flask:
    """Application factory for APEX EventHub."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    app = Flask(
        __name__,
        template_folder="../templates",
        static_folder="../static",
    )
    app.config["SECRET_KEY"] = settings.secret_key
    app.config["MAX_CONTENT_LENGTH"] = settings.max_content_length
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = not settings.is_local

    clients = AWSClientBundle(settings)
    app.extensions["apex"] = {
        "settings": settings,
        "clients": clients,
        "repo": DynamoDBRepository(clients, settings),
        "s3": S3ArchiveService(clients, settings),
        "sns": SNSAlertService(clients, settings),
    }

    @app.before_request
    def _before_request():
        g.request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        g.start_time = time.perf_counter()

        admin_api_route = request.path.startswith("/api/v1/") and (
            request.method == "GET" and request.path != "/api/v1/health"
            or request.path == "/api/v1/simulate"
        )
        if request.path == "/dashboard" or admin_api_route:
            if session.get("admin_authenticated"):
                return None
            supplied_key = request.headers.get("X-Admin-API-Key", "")
            if supplied_key and hmac.compare_digest(supplied_key, settings.admin_api_key):
                return None
            if request.path == "/dashboard":
                return redirect(url_for("login", next="/dashboard"))
            return jsonify({"error": "Unauthorized", "message": "Sign in to access dashboard data."}), 401

    @app.after_request
    def _after_request(response):
        response.headers["X-Request-ID"] = getattr(g, "request_id", "")
        elapsed_ms = round((time.perf_counter() - getattr(g, "start_time", time.perf_counter())) * 1000.0, 2)
        if request.path.startswith("/api/"):
            logger.info(
                "%s %s -> %s",
                request.method,
                request.path,
                response.status_code,
                extra={"status_code": response.status_code, "latency_ms": elapsed_ms},
            )
        return response

    @app.errorhandler(413)
    def _payload_too_large(_err):
        return jsonify({"error": "Payload Too Large", "message": "Request exceeds size limit."}), 413

    @app.errorhandler(400)
    def _bad_request(err):
        return jsonify({"error": "Bad Request", "message": getattr(err, "description", "Invalid request.")}), 400

    @app.errorhandler(404)
    def _not_found(_err):
        return jsonify({"error": "Not Found", "message": "Resource not found."}), 404

    @app.errorhandler(500)
    def _internal_error(err):
        logger.exception("Unhandled server error: %s", err)
        return jsonify({"error": "Internal Server Error", "message": "An unexpected error occurred."}), 500

    app.register_blueprint(api_bp)

    @app.route("/", methods=["GET"])
    def home():
        return render_template("home.html", app_env=settings.app_env)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if session.get("admin_authenticated"):
            return redirect(url_for("dashboard"))
        error = None
        if request.method == "POST":
            supplied_key = request.form.get("admin_key", "")
            if hmac.compare_digest(supplied_key, settings.admin_api_key):
                session.clear()
                session["admin_authenticated"] = True
                return redirect(url_for("dashboard"))
            error = "That admin key was not accepted. Try again."
        return render_template("login.html", error=error)

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        return redirect(url_for("home"))

    @app.route("/dashboard", methods=["GET"])
    def dashboard():
        return render_template("index.html", app_env=settings.app_env)

    return app
