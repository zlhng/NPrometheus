# NPrometheus Android releases

Install NP-Chat.apk and NP-Upload.apk on Android 8 or later. Connect the phone to the same Tailscale network as 100.101.95.88. Chat opens the default browser on port 3000. Upload uses port 8787. Both use HTTP inside the Tailscale tunnel. Only use these apps on the intended tailnet.

Enter the contents of mobile/private/upload-key.txt in NP Upload and tap Check latest job. The app saves a working key in private preferences. Keep the signing keystore and password in mobile/private backed up securely. Never distribute that directory with the APKs.

From the repository root, with the main stack running and eval/questions.yaml populated, start or recreate the worker using PowerShell.

    if (!(Test-Path mobile/private/upload-key.txt)) {
        New-Item -ItemType Directory -Force mobile/private
        [guid]::NewGuid().ToString("N") | Set-Content mobile/private/upload-key.txt -Encoding ascii
    }
    docker compose -f docker-compose.yml -f mobile/compose.yml up -d --no-deps --force-recreate mobile

The worker reuses the local nprometheus-rag image. Use docker logs nprometheus-mobile-1 for details. A restart interrupts the current job and clears status. Resubmit to retry. One job runs at a time. Keep the app open until Accepted appears. Processing then continues on the server.

PDFs are stored by content hash. Public GitHub default branch snapshots import only .cs files. Changed archives create separate directories and older snapshots stay indexed until removed manually. Limits are 200 MiB per PDF, 32 MiB per ZIP and 100 MiB or 10,000 source files after extraction. Only import trusted content. After the watcher records matching hashes, the worker runs the full existing eval/questions.yaml suite and writes reports under eval/results. It does not generate new questions.

Run ./mobile/build.ps1 in PowerShell 7 on this PC to rebuild. Update the SDK paths if needed. If the Tailscale IP changes, update Main.java and compose.yml, rebuild both apps and recreate the worker.


## Scanned PDFs

On this host VISION_MAX_PAGES=0 disables vision. A successful watcher pass can still produce zero chunks. For scanned PDFs, start mobile/ocr.ps1 with Windows PowerShell 5.1 and the original absolute PDF path as -Pdf before submitting the same PDF. This requires Windows Chinese OCR. The local cache under mobile/out/ocr is keyed by the original SHA-256. Wait for the pages file to appear before sending. The worker waits for complete, embeds the recognized text with page numbers, and checks the Qdrant count before full evaluation. Blank OCR pages yield no chunks. OCR output is sensitive. Keep the cache private.

An upload without an OCR cache must have at least one indexed chunk or the worker reports an error. The 667-question suite is independent of the uploaded PDF. Its scores alone cannot establish extraction accuracy for new pages.

## Review notes

- Jobs run in a daemon thread. Container restarts lose status and pending evaluation work. Resubmit the same content after recovery. A durable job queue and persisted report identifier would improve this.
- The worker infers a report from new JSON filenames. Concurrent manual eval runs in the same folder can make that ambiguous.
- Immutable GitHub snapshots can leave stale source in search after later imports. Only public default-branch C# files are imported.
- The Android uploader keeps the key in app-private preferences, uses the default HTTP stack over the Tailscale address, and relies on the activity staying alive until acceptance. For shared devices, consider Android Keystore and a background transfer service.
