"""BTC Futures Intraday — motor de análisis, backtest y alertas.

El núcleo (datos, motor, backtest, worker) no depende de Streamlit ni de Plotly,
así el worker de alertas corre liviano en GitHub Actions o en cualquier servidor.
"""

__version__ = "3.0.0"
