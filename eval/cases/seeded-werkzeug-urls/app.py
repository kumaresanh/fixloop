from flask import Flask, redirect, request
from werkzeug.urls import url_quote

app = Flask(__name__)


@app.route("/go")
def go():
    target = request.args.get("to", "")
    return redirect("/search/" + url_quote(target))


@app.route("/search/<path:q>")
def search(q):
    return f"results for {q}"
