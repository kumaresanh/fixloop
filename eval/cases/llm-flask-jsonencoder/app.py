from decimal import Decimal

from flask import Flask, jsonify
from flask.json import JSONEncoder


class MoneyEncoder(JSONEncoder):
    def default(self, o):
        if isinstance(o, Decimal):
            return str(o)          # keep exact cents, never a float
        return super().default(o)


app = Flask(__name__)
app.json_encoder = MoneyEncoder


@app.route("/price")
def price():
    return jsonify(amount=Decimal("19.99"), currency="EUR")
