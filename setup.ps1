# Senticast Alpha — Phase 0 PoC Environment Setup
Write-Host "Checking PowerShell Execution Policy..." -ForegroundColor Cyan
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser -Force

Write-Host "Creating Python virtual environment..." -ForegroundColor Cyan
python -m venv .venv

Write-Host "Activating virtual environment..." -ForegroundColor Cyan
# Using the call operator & to ensure the script runs correctly
& .\.venv\Scripts\Activate.ps1

Write-Host "Installing dependencies (This may take a few minutes for GPU binaries)..." -ForegroundColor Cyan
pip install --upgrade pip
pip install -r requirements.txt

Write-Host "Downloading spaCy en_core_web_sm model..." -ForegroundColor Cyan
python -m spacy download en_core_web_sm

Write-Host "`n--- Verification ---" -ForegroundColor Yellow
python -c "import torch; print(f'PyTorch Version: {torch.__version__}'); print(f'GPU Available: {torch.cuda.is_available()}')"

Write-Host "`nSenticast Alpha PoC environment ready!" -ForegroundColor Green