# Copyright © 2025, SAS Institute Inc., Cary, NC, USA.  All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import uvicorn

from .config import HOST_PORT, MCP_RELOAD


def main() -> None:
    uvicorn.run(
        "sas_mcp_server.mcp_server:app", host="0.0.0.0", port=HOST_PORT, reload=MCP_RELOAD
    )


if __name__ == "__main__":
    main()