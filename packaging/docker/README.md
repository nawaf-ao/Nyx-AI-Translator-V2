# SubNyx local provider stack

Keep the Compose project name `nyx-local-providers` and existing `ollama-data`, `libretranslate-data` and `argos-data` volumes when upgrading. Use `down` without `-v` to retain the downloaded models.

This optional Docker Compose stack keeps Ollama, LibreTranslate, Argos, and their models out of the host Python installation. Its ports bind only to localhost.

Start and download the small models:

```powershell
docker compose -f packaging/docker/docker-compose.local-providers.yml up -d --build
```

The stack provides:

- Ollama at `http://localhost:11434`, using the small multilingual `qwen2.5:3b` model.
- LibreTranslate at `http://localhost:5000`, limited to English and Arabic.
- Argos at `http://localhost:5001`, with the English-to-Arabic package installed in its own volume.

Stop the services while retaining downloaded models:

```powershell
docker compose -f packaging/docker/docker-compose.local-providers.yml down
```

Remove the services and every downloaded model/package:

```powershell
docker compose -f packaging/docker/docker-compose.local-providers.yml down -v --remove-orphans
```
