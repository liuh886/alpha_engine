/**
 * Cloudflare Worker entrypoint for Alpha Engine Factor Results API v1.
 *
 * Uses generated `Env` from `worker-configuration.d.ts` (`wrangler types`).
 * No Qlib, no pandas, no runtime computation — serves verified immutable JSON
 * snapshots from the private R2 bucket binding `FACTOR_BUCKET`.
 */

import { handleRequest } from "./handler.ts";

export default {
  async fetch(request: Request, env: Env, _ctx: ExecutionContext): Promise<Response> {
    return handleRequest(request, env);
  },
} satisfies ExportedHandler<Env>;
