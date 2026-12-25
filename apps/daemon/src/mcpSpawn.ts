// The daemon's MCP spawn: every owner-approved server runs inside the bubblewrap sandbox. spawnMcpProcess
// refuses unless the sandbox proof passes, and it passes only the environment names the record lists.
import type { McpSpawn } from "@faraday/kernel";
import { dirname } from "node:path";
import { browserStorePaths, dataDirDenyPaths } from "../../sys/src/index.ts";
import { spawnMcpProcess } from "../../sys/src/mcpProcess.ts";

export const daemonMcpSpawn: McpSpawn = (request) =>
  spawnMcpProcess(request.spec, {
    workspaceRoot: request.workspaceRoot,
    network: request.network,
    localAddresses: request.localAddresses,
    passEnv: request.env,
    approvedHash: request.approvedHash,
    home: request.places.home,
    serversDir: request.places.serversDir,
    // serversDir is <dataDir>/mcp-servers, so its parent is the data folder.
    denyPaths: [...browserStorePaths(), ...(request.places.serversDir ? dataDirDenyPaths(dirname(request.places.serversDir)) : [])],
  });
