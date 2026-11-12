import fs from "node:fs"
import path from "node:path"
import readline from "node:readline"
import { pathToFileURL } from "node:url"
import os from "node:os"
import { chromium } from "playwright-core"

const HOME = process.env.HOME || os.homedir()
const PROFILE = process.env.REDDIT_PROFILE || path.join(HOME, ".local/share/kilo-reddit/profile")
const HEADLESS = process.env.REDDIT_HEADLESS !== "0"
const MINIMIZED = process.env.REDDIT_MINIMIZED !== "0"
const BROWSER_MODE = HEADLESS ? "headless" : MINIMIZED ? "headed-minimized" : "headed"
if (!path.isAbsolute(PROFILE)) throw new Error("REDDIT_PROFILE must be an absolute path")
const CACHE = new Map()
const TTL = 15 * 60 * 1000
const TOOL_NAMES = ["reddit_search", "reddit_read", "reddit_status"]
const BROWSER_EXECUTABLE = [
  process.env.REDDIT_BROWSER_EXECUTABLE,
].filter(Boolean).find((candidate) => fs.existsSync(candidate))
let lock
let lastNavigation = 0
let lastAccess = null

const TOOLS = [
  {
    name: "reddit_status",
    description: "Check local profile and browser availability. Set check_live=true to test the saved login without exposing account details.",
    inputSchema: { type: "object", properties: { check_live: { type: "boolean", default: false } }, additionalProperties: false },
  },
  {
    name: "reddit_search",
    description: "Search Reddit and return a shortlist of post links and metadata. Does not open every result.",
    inputSchema: {
      type: "object",
      required: ["query"],
      properties: {
        query: { type: "string", description: "Search terms, up to 500 characters" },
        subreddit: { type: "string", description: "Optional subreddit name, without r/" },
        time: { type: "string", enum: ["day", "week", "month", "year", "all"], default: "all" },
        sort: { type: "string", enum: ["relevance", "new", "top"], default: "relevance" },
        limit: { type: "integer", minimum: 1, maximum: 10, default: 6 },
      },
      additionalProperties: false,
    },
  },
  {
    name: "reddit_read",
    description: "Read one Reddit thread with a bounded comment budget, and rank its evidence against your question.",
    inputSchema: {
      type: "object",
      required: ["url", "question"],
      properties: {
        url: { type: "string", description: "HTTPS reddit.com or old.reddit.com /comments/ permalink" },
        question: { type: "string", description: "What you want to learn from this thread" },
        comment_budget: { type: "integer", minimum: 1, maximum: 40, default: 12 },
      },
      additionalProperties: false,
    },
  },
]

const clean = (value, max = 1200) => String(value ?? "").replace(/\s+/g, " ").trim().slice(0, max)
const fail = (code, message) => ({ content: [{ type: "text", text: JSON.stringify({ error: { code, message } }) }], isError: true })
const success = (data) => ({ content: [{ type: "text", text: JSON.stringify(data, null, 2) }] })

export class ToolError extends Error {
  constructor(code, message, details = {}) { super(message); this.code = code; this.details = details }
}

export function safeFailure(error) {
  if (!(error instanceof ToolError)) return fail("REQUEST_FAILED", "The browser request could not be completed. Check local browser/profile availability; no account data is returned.")
  return { content: [{ type: "text", text: JSON.stringify({ error: { code: error.code, message: error.message, ...error.details } }) }], isError: true }
}

export function classifyAccess({ url, httpStatus = null, body = "", title = "", content = false, loginForm = false, userControl = false, sessionStatePresent = false }) {
  let parsed
  try { parsed = new URL(url) } catch { return { access_state: "unknown", authenticated: null, http_status: httpStatus } }
  const blockedText = /you've been blocked by network security|unusual traffic|verify you are human|request blocked|access denied/i
  const blocked = httpStatus === 403 || httpStatus === 429 || (!content && blockedText.test(`${title}\n${body.slice(0, 5000)}`))
  const login = httpStatus === 401 || /\/login(?:\/|$)/.test(parsed.pathname) || loginForm
  return {
    access_state: blocked ? "blocked" : login ? "login-required" : content ? "content" : "unknown",
    authenticated: blocked ? null : login ? false : userControl ? true : null,
    session_state_present: sessionStatePresent,
    http_status: httpStatus,
    final_host: parsed.hostname,
    final_path: parsed.pathname,
    ...(blocked ? { next_step: "Open the same profile manually to inspect the block; do not retry around it." }
      : login || !sessionStatePresent && !userControl ? { next_step: "Log in once in the dedicated profile." } : {}),
  }
}

export function buildSearchUrl({ query, subreddit, time = "all", sort = "relevance", limit = 6 }) {
  if (typeof query !== "string" || query.length > 500) throw new ToolError("INVALID_ARGUMENT", "query must be text of at most 500 characters")
  query = clean(query, 500)
  if (!query) throw new ToolError("INVALID_ARGUMENT", "query is required")
  if (subreddit && (typeof subreddit !== "string" || !/^[A-Za-z0-9_]{2,100}$/.test(subreddit))) throw new ToolError("INVALID_ARGUMENT", "subreddit must contain only letters, numbers or underscores")
  if (!["day", "week", "month", "year", "all"].includes(time)) throw new ToolError("INVALID_ARGUMENT", "time must be day, week, month, year or all")
  if (!["relevance", "new", "top"].includes(sort)) throw new ToolError("INVALID_ARGUMENT", "sort must be relevance, new or top")
  limit = Math.max(1, Math.min(10, Number.isInteger(limit) ? limit : 6))
  const text = `${query}${subreddit ? ` subreddit:${subreddit}` : ""}`
  return { url: `https://www.reddit.com/search/?q=${encodeURIComponent(text)}&sort=${sort}&t=${time}`, limit }
}

export function validateThreadUrl(value) {
  let url
  try { url = new URL(value) } catch { throw new ToolError("INVALID_ARGUMENT", "a full Reddit thread URL is required") }
  if (url.username || url.password || url.protocol !== "https:" || !["reddit.com", "www.reddit.com", "old.reddit.com"].includes(url.hostname) || !/\/comments\/[a-z0-9]+(?:\/|$)/i.test(url.pathname)) {
    throw new ToolError("INVALID_ARGUMENT", "only an HTTPS Reddit /comments/ permalink is allowed")
  }
  url.hash = ""
  return url.toString()
}

export function lexicalScore(question, text) {
  const terms = new Set(clean(question).toLowerCase().match(/[a-z0-9_]{3,}/g) || [])
  const words = new Set(clean(text).toLowerCase().match(/[a-z0-9_]{3,}/g) || [])
  return terms.size ? [...terms].filter((term) => words.has(term)).length / terms.size : 0
}

export function assertEmbeddings(data, expected) {
  if (!Array.isArray(data) || data.length !== expected) throw new Error("invalid embedding count")
  return data.map((row) => {
    if (!Array.isArray(row.embedding) || row.embedding.length !== 768 || row.embedding.some((x) => typeof x !== "number" || !Number.isFinite(x))) throw new Error("invalid embedding shape")
    const norm = Math.hypot(...row.embedding)
    if (!norm) throw new Error("zero embedding")
    return row.embedding.map((x) => x / norm)
  })
}

const cosine = (a, b) => a.reduce((total, value, i) => total + value * b[i], 0)

async function rankPassages(question, passages) {
  const texts = passages.map((p) => p.text)
  try {
    const response = await fetch("http://127.0.0.1:11434/v1/embeddings", {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ model: "embeddinggemma:300m", input: [question, ...texts] }),
      signal: AbortSignal.timeout(20000),
    })
    if (!response.ok) throw new Error("embedding service unavailable")
    const payload = await response.json()
    const vectors = assertEmbeddings(payload.data, texts.length + 1)
    return passages.map((passage, i) => ({ ...passage, relevance: Number(cosine(vectors[0], vectors[i + 1]).toFixed(3)) }))
      .sort((a, b) => b.relevance - a.relevance)
  } catch {
    return passages.map((passage) => ({ ...passage, relevance: Number(lexicalScore(question, passage.text).toFixed(3)), ranking_fallback: "lexical; local embeddings unavailable" }))
      .sort((a, b) => b.relevance - a.relevance)
  }
}

function takeProfileLock() {
  const file = `${PROFILE}.lock`
  try {
    const fd = fs.openSync(file, "wx", 0o600)
    fs.writeFileSync(fd, String(process.pid))
    return () => { fs.closeSync(fd); fs.unlinkSync(file) }
  } catch (error) {
    if (error.code !== "EEXIST") throw error
    const owner = Number(fs.readFileSync(file, "utf8"))
    if (!Number.isSafeInteger(owner) || owner <= 0) throw new ToolError("PROFILE_BUSY", "The dedicated profile lock cannot be verified; no browser started.")
    try { process.kill(owner, 0) } catch (check) {
      if (check.code === "ESRCH") { fs.unlinkSync(file); return takeProfileLock() }
    }
    throw new ToolError("PROFILE_BUSY", "Another research or login process owns this profile. Close it before trying again.")
  }
}

export async function minimizeBrowserWindow(page, context) {
  const session = await context.newCDPSession(page)
  try {
    const { windowId } = await session.send("Browser.getWindowForTarget")
    await session.send("Browser.setWindowBounds", { windowId, bounds: { windowState: "minimized" } })
  } catch {
    throw new ToolError("WINDOW_CONTROL_FAILED", "The normal browser could not minimize its window; no Reddit navigation was attempted.")
  } finally { await session.detach() }
}

async function withBrowser(action, headless = HEADLESS, minimized = MINIMIZED) {
  const previous = lock ?? Promise.resolve()
  let release
  lock = new Promise((resolve) => { release = resolve })
  await previous
  let context
  let unlock
  try {
    fs.mkdirSync(PROFILE, { recursive: true, mode: 0o700 })
    fs.chmodSync(PROFILE, 0o700)
    unlock = takeProfileLock()
    context = await chromium.launchPersistentContext(PROFILE, { headless, executablePath: BROWSER_EXECUTABLE, viewport: { width: 1280, height: 900 }, acceptDownloads: false })
    const page = await context.newPage()
    if (!headless && minimized) await minimizeBrowserWindow(page, context)
    return await action(page, context)
  } finally {
    try {
      if (context) await context.close().catch(() => {})
      if (unlock) unlock()
    } finally { release() }
  }
}

async function inspectAccess(page, context, response) {
  const signals = await page.evaluate(() => ({
    title: document.title,
    body: document.body?.innerText?.slice(0, 5000) || "",
    content: !!document.querySelector("shreddit-post, search-telemetry-tracker, .link, .search-result-unit, [data-testid='search-result'], a[href*='/comments/']"),
    loginForm: !!document.querySelector('form[action*="login"], input[autocomplete="current-password"]'),
    userControl: !!document.querySelector('[data-testid="user-drawer-button"], button[aria-label="Open user drawer"], #USER_DROPDOWN_ID, [data-testid="user-menu-button"]'),
  }))
  // Presence only: neither cookie names nor values leave this process or enter model context.
  const sessionStatePresent = (await context.cookies("https://www.reddit.com")).some((cookie) => ["reddit_session", "token_v2"].includes(cookie.name))
  lastAccess = classifyAccess({ ...signals, url: page.url(), httpStatus: response?.status() ?? null, sessionStatePresent })
  return lastAccess
}

async function loadPage(page, url) {
  const navigationFile = path.join(PROFILE, ".research-navigation-time")
  try { lastNavigation = Math.max(lastNavigation, Number(fs.readFileSync(navigationFile, "utf8")) || 0) } catch {}
  const delay = Math.max(0, Math.min(lastNavigation, Date.now()) + 4000 - Date.now())
  if (delay) await new Promise((resolve) => setTimeout(resolve, delay))
  lastNavigation = Date.now()
  fs.writeFileSync(navigationFile, String(lastNavigation), { mode: 0o600 })
  return page.goto(url, { waitUntil: "domcontentloaded", timeout: 30000 })
}

async function navigate(page, context, url) {
  const response = await loadPage(page, url)
  await page.waitForTimeout(1000)
  const parsed = new URL(page.url())
  if (!["reddit.com", "www.reddit.com", "old.reddit.com"].includes(parsed.hostname)) throw new ToolError("UNSAFE_REDIRECT", "Reddit redirected outside the supported hosts; no content was read.")
  const access = await inspectAccess(page, context, response)
  if (access.access_state === "blocked") throw new ToolError("BLOCKED", "Reddit denied this browser request. The cause is not established; no retry or evasion was attempted.", access)
  if (access.access_state === "login-required") throw new ToolError("SESSION_EXPIRED", "Log in again in the same dedicated profile.", access)
  return access
}

async function search(query, options) {
  const { url, limit } = buildSearchUrl({ query, ...options })
  return withBrowser(async (page, context) => {
    await navigate(page, context, url)
    await page.waitForSelector("a[href*='/comments/']", { timeout: 10000, state: "attached" }).catch(() => {})
    const posts = await page.evaluate(() => {
      const text = (node, selector) => {
        const element = selector ? node?.querySelector(selector) : node
        return (element?.textContent || "").replace(/\s+/g, " ").trim()
      }
      const result = []
      for (const link of document.querySelectorAll("a[href*='/comments/']")) {
        const node = link.closest("shreddit-post, search-telemetry-tracker, article, .search-result-unit, [data-testid='search-result'], [data-testid='post-container']") || link.parentElement
        const title = text(node, "h1, h2, h3, [slot='title'], .title") || text(link)
        if (!title || /^(\d+\s*)?(comments?|share|save|open|view post)\s*$/i.test(title)) continue
        const url = new URL(link.href)
        if (url.protocol !== "https:" || !["reddit.com", "www.reddit.com", "old.reddit.com"].includes(url.hostname)) continue
        url.search = ""
        url.hash = ""
        const context = text(node)
        result.push({
          title: title.slice(0, 500),
          url: url.toString(),
          subreddit: node?.getAttribute("subreddit") || node?.getAttribute("data-subreddit-name") || (url.pathname.match(/\/r\/([^/]+)/)?.[1] || ""),
          score_text: node.getAttribute("score") || text(node, "[data-testid='vote-count'], .score") || (context.match(/([\d.,]+[KM]?)\s+(?:votes?|upvotes?)/i)?.[1] || ""),
          date_text: node.querySelector("time")?.getAttribute("datetime") || text(node, "time"),
          comments_text: text(node, "[data-testid='comments-page-action-button'], .comments, button[aria-label*='comment']") || (context.match(/([\d.,]+[KM]?)\s+comments?/i)?.[0] || ""),
          context: context.slice(0, 700),
        })
      }
      return result
    })
    const unique = [...new Map(posts.map((post) => [post.url, post])).values()].slice(0, limit)
    if (!unique.length) throw new ToolError("EXTRACTION_FAILED", "The page loaded, but no supported Reddit search cards were found.", lastAccess ?? {})
    return unique
  })
}

async function expandRelevantComments(page, context, question, budget) {
  for (let attempt = 0; attempt < 3; attempt++) {
    if (await page.locator("shreddit-comment, .comment").count() >= budget) break
    const buttons = page.getByRole("button", { name: /^(view|show|load) more (comments|replies)|^more replies/i })
    const options = []
    for (let index = 0; index < Math.min(15, await buttons.count()); index++) {
      const button = buttons.nth(index)
      if (!await button.isVisible()) continue
      const branch = await button.evaluate((node) => (node.closest("shreddit-comment, .comment")?.textContent || node.textContent || "").slice(0, 1200))
      options.push({ button, score: lexicalScore(question, branch) })
    }
    options.sort((a, b) => b.score - a.score)
    if (!options.length) break
    await options[0].button.click({ timeout: 3000 })
    await page.waitForTimeout(400)
    const access = await inspectAccess(page, context)
    if (access.access_state === "blocked") throw new ToolError("BLOCKED", "Reddit blocked comment expansion; no retry was attempted.", access)
  }
}

export async function extractPage(page, { question, commentBudget = 12, rank = true }) {
  commentBudget = Math.max(1, Math.min(40, Number.isInteger(commentBudget) ? commentBudget : 12))
  const result = await page.evaluate((budget) => {
    const text = (node, selector) => {
      const element = selector ? node?.querySelector(selector) : node
      return (element?.textContent || "").replace(/\s+/g, " ").trim()
    }
    const post = document.querySelector("shreddit-post, .link")
    const body = post?.querySelector(".md, [data-testid='post-content'], [slot='text-body'], [data-adclicklocation='text'], [id$='-post-rtjson-content']")
      || (post?.id ? document.getElementById(`${post.id}-post-rtjson-content`) : null)
    const postText = text(body).slice(0, 2000)
    const candidates = [post?.getAttribute("content-href"), ...[...(post?.querySelectorAll("img[src], video[src], source[src], a[href]") || [])].map((node) => node.src || node.href)]
    const media = [...new Set(candidates.filter((value) => {
      try { const url = new URL(value); return url.protocol === "https:" && !url.username && !url.password && ["i.redd.it", "preview.redd.it", "v.redd.it"].includes(url.hostname) && value.length <= 600 }
      catch { return false }
    }))].slice(0, 4)
    const comments = []
    const nodes = [...document.querySelectorAll("shreddit-comment, .comment")]
    for (const node of nodes) {
      const owned = (selector) => [...node.querySelectorAll(selector)].find((element) => element.closest("shreddit-comment, .comment") === node)
      const bodyNode = owned(".md, [data-testid='comment-content'], [slot='comment'], [data-adclicklocation='text']")
      const body = text(bodyNode)
      if (!body) continue
      const link = node.getAttribute("permalink") || owned("a[href*='/comments/']")?.href || ""
      comments.push({
        text: body.slice(0, 1200),
        author: node.getAttribute("author") || text(owned(".author, [data-testid='comment_author_link']")).slice(0, 100),
        url: link.startsWith("http") ? link : link ? new URL(link, location.origin.startsWith("http") ? location.origin : "https://www.reddit.com").toString() : location.href,
        score: node.getAttribute("score") || text(owned(".score")).slice(0, 30),
        depth: node.getAttribute("depth") || "",
        parent: node.getAttribute("parent-permalink") || "",
        date: owned("time")?.getAttribute("datetime") || "",
        direct_comment_link: !!link,
      })
      if (comments.length >= Math.min(40, budget * 3)) break
    }
    return {
      title: (text(post, "h1, [data-testid='post-title'], a.title") || text(document, "h1")).slice(0, 500),
      subreddit: (post?.getAttribute("subreddit") || post?.getAttribute("subreddit-name") || post?.getAttribute("data-subreddit-name") || (location.pathname.match(/\/r\/([^/]+)/)?.[1] || "")).slice(0, 100),
      post: postText,
      post_content_kind: postText ? "text" : media.length ? "media" : post?.getAttribute("post-type") || "unknown",
      media,
      score: post?.getAttribute("score") || text(post, ".score").slice(0, 30),
      date: post?.querySelector("time")?.getAttribute("datetime") || "",
      comments, comments_loaded: nodes.length,
    }
  }, commentBudget)
  if (!result.title && !result.post && !result.comments.length) throw new Error("EXTRACTION_FAILED: no thread content found; login or selector review required")
  return rank ? presentThread(result, question, commentBudget, page.url()) : result
}

export async function presentThread(result, question, budget, sourceUrl, ranker = rankPassages) {
  const comments = result.comments.map((comment) => {
    try { return { ...comment, url: validateThreadUrl(comment.url) } }
    catch { return { ...comment, url: sourceUrl, direct_comment_link: false } }
  })
  const ranked = await ranker(question, [
    { kind: "post", text: `${result.title}\n${result.post}`, url: sourceUrl, date: result.date },
    ...comments.map((comment, index) => ({ kind: "comment", ...comment, comment_index: index })),
  ])
  const selected = ranked.filter((entry) => entry.kind === "comment").slice(0, budget)
  const build = () => ({
    source_url: sourceUrl, title: result.title, post: result.post, post_content_kind: result.post_content_kind || "unknown", media: result.media || [], subreddit: result.subreddit, score: result.score, date: result.date,
    comments: selected.map(({ kind, comment_index, ...comment }) => comment),
    evidence: ranked.filter((entry) => entry.kind === "post" || selected.includes(entry)).map((original) => {
      const { text, ...entry } = original
      return { ...entry, ...(entry.kind === "comment" ? { comment_index: selected.indexOf(original) } : {}) }
    }),
    coverage: { comments_returned: selected.length, comments_loaded: result.comments_loaded, comment_budget: budget, post_text_available: !!result.post, media_text_not_extracted: !!result.media?.length, not_a_complete_thread: true, truncated_for_output_budget: selected.length < Math.min(budget, result.comments.length) },
  })
  let output = build()
  while (JSON.stringify(output).length > 10000 && selected.length) { selected.pop(); output = build() }
  return output
}

export async function cached(url, action) {
  const hit = CACHE.get(url)
  if (hit && Date.now() - hit.time < TTL) return hit.value
  const value = await action()
  CACHE.set(url, { time: Date.now(), value })
  if (CACHE.size > 32) CACHE.delete(CACHE.keys().next().value)
  return value
}

async function callTool(name, args) {
  if (name === "reddit_status") {
    if (args.check_live !== undefined && typeof args.check_live !== "boolean") throw new ToolError("INVALID_ARGUMENT", "check_live must be a boolean")
    const status = { profile_configured: fs.existsSync(PROFILE), browser_available: !!BROWSER_EXECUTABLE || fs.existsSync(chromium.executablePath()), browser_mode: BROWSER_MODE, authenticated: null, live_check_performed: false, last_access: lastAccess }
    if (args.check_live) {
      status.live_check_performed = true
      await withBrowser(async (page, context) => {
        const response = await loadPage(page, "https://www.reddit.com/settings/account")
        await page.waitForTimeout(1000)
        Object.assign(status, await inspectAccess(page, context, response))
      })
    }
    return status
  }

  if (name === "reddit_search") return { results: await search(args.query, args), source: "reddit browser search", browser_mode: BROWSER_MODE, access: lastAccess }
  if (name === "reddit_read") {
    const url = validateThreadUrl(args.url)
    if (typeof args.question !== "string" || !args.question.trim() || args.question.length > 2000) throw new ToolError("INVALID_ARGUMENT", "question must be text of 1..2000 characters")
    const question = clean(args.question, 2000)
    const budget = Math.max(1, Math.min(40, Number.isInteger(args.comment_budget) ? args.comment_budget : 12))
    const data = await cached(JSON.stringify([url, budget]), () => withBrowser(async (page, context) => {
      await navigate(page, context, url)
      await page.waitForSelector("shreddit-post, .link", { timeout: 10000 }).catch(() => {})
      await expandRelevantComments(page, context, question, budget)
      return extractPage(page, { question, commentBudget: budget, rank: false })
    }))
    return presentThread(data, question, budget, url)
  }
  throw new Error(`unknown tool ${name}`)
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url && process.argv.includes("--login")) {
  await withBrowser(async (page, context) => {
    await page.goto("https://www.reddit.com/login/", { waitUntil: "domcontentloaded" })
    console.error("Log in in this window, then press Enter here. The tool will report safe session evidence before closing.")
    for await (const _ of readline.createInterface({ input: process.stdin })) { void _; break }
    console.error(JSON.stringify(await inspectAccess(page, context), null, 2))
  }, false, false)
  process.exit(0)
}

async function serve() {
  const serverInfo = { name: "reddit-research", version: "1.1.0" }
  for await (const line of readline.createInterface({ input: process.stdin })) {
  if (!line.trim()) continue
  let message
  try { message = JSON.parse(line) } catch { continue }
  const { id, method, params } = message
  try {
    if (method === "initialize") {
      process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, result: { protocolVersion: "2024-11-05", capabilities: { tools: {} }, serverInfo } }) + "\n")
    } else if (method === "tools/list") {
      process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, result: { tools: TOOLS } }) + "\n")
    } else if (method === "tools/call") {
      if (!TOOL_NAMES.includes(params?.name)) throw new Error("unknown tool")
      if (params.arguments != null && (typeof params.arguments !== "object" || Array.isArray(params.arguments))) throw new ToolError("INVALID_ARGUMENT", "arguments must be an object")
      const result = await callTool(params.name, params.arguments ?? {})
      process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, result: success(result) }) + "\n")
    } else if (id !== undefined && method !== "notifications/initialized") {
      process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, error: { code: -32601, message: "method not found" } }) + "\n")
    }
  } catch (error) {
    if (id !== undefined) process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, result: safeFailure(error) }) + "\n")
  }
  }
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) await serve()
