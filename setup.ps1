# Senticast Alpha — Phase 0 PoC Environment Setup
# Run this script from the project root in PowerShell.

Write-Host "Creating Python virtual environment..."
python -m venv .venv

Write-Host "Activating virtual environment..."
.\.venv\Scripts\Activate.ps1

Write-Host "Installing dependencies from requirements.txt..."
pip install --upgrade pip
pip install -r requirements.txt

Write-Host "Downloading spaCy en_core_web_sm model..."
python -m spacy download en_core_web_sm

Write-Host ""
Write-Host "Senticast Alpha PoC environment ready"
