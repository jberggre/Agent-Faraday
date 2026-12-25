// What web_search says when the search site sends no results: turned away, truly nothing, or a page it cannot read.

const WHAT_TO_DO = "Searching again with other words will not help. Tell the owner: wait a while and try later, or set up SearXNG on the Connect page, under Web search.";

/** `how` is what gave the block away, such as "HTTP 429". */
export const searchBlocked = (site: string, how: string): string => `${site} blocked this search (${how}), so nothing was searched. ${WHAT_TO_DO}`;

/** The codes a search site uses to turn a program away. DuckDuckGo sends its robot check as 202. */
export const BLOCK_CODES = new Set([202, 403, 429]);

// Markup only, so that a search for these words, or a result about them, is not taken for a block.
const ROBOT_CHECK = /id="challenge-form"|class="[^"]*(anomaly-modal|g-recaptcha|cf-challenge)|action="[^"]*anomaly\.js/i;
const NOTHING_FOUND = /class="[^"]*(no-results|result--no-result)[\s"]/i;

/** For a DuckDuckGo page with no result links on it. */
export function emptyPage(html: string, query: string): string {
  if (ROBOT_CHECK.test(html)) throw new Error(searchBlocked("DuckDuckGo", "a robot check"));
  if (NOTHING_FOUND.test(html)) return `No results for "${query}".`;
  throw new Error(`Faraday could not read the results page, so it is not known whether there are results. The search site may be blocking it or may have changed its page. ${WHAT_TO_DO}`);
}

/** For a SearXNG answer with no results. It names the engines that did not answer it. */
export function emptyJson(unresponsive: unknown, query: string): string {
  const failed = Array.isArray(unresponsive) ? unresponsive.map((entry) => (Array.isArray(entry) ? `${entry[0]} (${entry[1]})` : String(entry))) : [];
  if (failed.length === 0) return `No results for "${query}".`;
  throw new Error(`SearXNG found nothing, and these search engines did not answer it: ${failed.join(", ").slice(0, 300)}. So this may not mean there are no results. Tell the owner if it keeps happening.`);
}
