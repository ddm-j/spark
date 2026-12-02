# -*- coding: utf-8 -*-
"""Curses TUI for a running job (`spark attach`, `spark run -y`).

  model.py   what to show: job state + spark.log tail + parsed progress
  render.py  how it looks: pure functions, screen rows of (text, style)
  app.py     curses glue: drawing, keys, stop/kill actions
"""
