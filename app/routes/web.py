import hmac

from flask import Blueprint, current_app, redirect, render_template, request, session, url_for

from app.routes.api import SCENARIOS

web_bp = Blueprint("web", __name__)


@web_bp.context_processor
def environment():
    return {"app_env": current_app.extensions["apex"]["settings"].app_env}


def valid_admin_key(value):
    expected = current_app.extensions["apex"]["settings"].admin_api_key
    return bool(value and expected) and hmac.compare_digest(value.encode(), expected.encode())


@web_bp.route("/", methods=["GET"])
def home():
    return render_template("home.html")


@web_bp.route("/login", methods=["GET", "POST"])
def login():
    if session.get("admin_authenticated"):
        return redirect(url_for("web.dashboard"))
    error = None
    if request.method == "POST":
        supplied_key = request.form.get("admin_key", "")
        if valid_admin_key(supplied_key):
            session.clear()
            session["admin_authenticated"] = True
            return redirect(url_for("web.dashboard"))
        error = "That admin key was not accepted. Try again."
    return render_template("login.html", error=error)


@web_bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("web.home"))


@web_bp.route("/dashboard", methods=["GET"])
def dashboard():
    return render_template("index.html", scenarios=SCENARIOS)
