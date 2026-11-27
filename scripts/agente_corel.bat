@echo off
rem Agente: analisa o pedido e exporta os itens no CorelDRAW aberto (SIMULACAO).
rem Uso: arraste o .cdr em cima deste arquivo. Para so ver o plano: agente_corel.bat "pedido.cdr" --so-plano
cd /d "%~dp0.."
set PYTHONPATH=fase3-parser
set PYTHONIOENCODING=utf-8
set PYTHON=%LOCALAPPDATA%\Programs\Python\Python312\python.exe
if not exist "%PYTHON%" set PYTHON=python
"%PYTHON%" -m zcfreader.agente_corel %*
pause
