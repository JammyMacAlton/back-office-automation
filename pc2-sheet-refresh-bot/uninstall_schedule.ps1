$TaskName = "PC2 Sheet Refresh Bot"
schtasks /Delete /TN $TaskName /F
Write-Host "Removed task $TaskName (if it existed)"
