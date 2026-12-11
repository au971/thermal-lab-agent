"""Run model: durable store/executor (service) and shared event helpers.

The package itself imports nothing, so ``executor``/``service``/``store`` can
import each other's siblings without a package-level import cycle. Use
``from automation.runs import service``.
"""
