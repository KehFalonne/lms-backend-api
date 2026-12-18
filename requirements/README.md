# Backend dependencies

- `base.txt` contains the shared application dependencies.
- `production.txt` includes the base dependencies and production packages.
- `development.txt` includes production dependencies plus testing and development tools.
- `frozen-windows-py312.txt` records `pip freeze` from the Windows Python 3.12 virtual environment. It is a snapshot of that environment and can include transitive and development packages. Use the environment-specific files above for Docker and deployment.

From the backend directory, install dependencies into your active virtual environment with

```powershell
python -m pip install -r requirements/development.txt
```

For a production environment, use

```powershell
python -m pip install -r requirements/production.txt
```

The recorded environment did not contain `sentry-sdk`, which remains in the production requirements. Installing the development requirements will also install it.
