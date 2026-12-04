import os
import webbrowser

import uvicorn

if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    print(f"\n  Agentic AI Bot running at http://localhost:{port}\n")
    webbrowser.open(f"http://localhost:{port}")
    uvicorn.run("app.main:app", host="127.0.0.1", port=port, reload=False)
