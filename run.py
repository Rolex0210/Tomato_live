"""Launch the assessment build or generate the local Compose configuration."""
import os
import secrets
import sys
from pathlib import Path

os.chdir(Path(__file__).resolve().parent)
path = Path(".env")
if not path.exists():
    with open(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),"w") as f:
        f.write(Path(".env.example").read_text()+"\nJWT_SECRET="+secrets.token_hex(32)+"\n")
if "--init" in sys.argv:
    print("Local .env ready")
    sys.exit(0)
for line in path.read_text().splitlines():
    if line.strip() and not line.startswith("#"):
        name,value = line.split("=",1)
        os.environ.setdefault(name,value)
if "--admin" in sys.argv:
    from app.security import configure, provision
    from app.store import migrate, tx
    configure()
    migrate()
    with tx(True) as c:
        actor = provision(c,"admin")
    print(actor["token"])
elif "--simulate" in sys.argv:
    from simulate import simulate
    simulate("http://127.0.0.1:8000",int(sys.argv[2]) if len(sys.argv)>2 else 200)
else:
    import uvicorn
    uvicorn.run("app.main:app",host="127.0.0.1",port=8000)
