import test from "node:test"
import assert from "node:assert/strict"
import fs from "node:fs"
import { spawn } from "node:child_process"
import { once } from "node:events"
import readline from "node:readline"
import { buildSearchUrl, validateThreadUrl, lexicalScore, assertEmbeddings, classifyAccess, safeFailure, ToolError, presentThread, cached, minimizeBrowserWindow } from "./server.mjs"

const SERVER = new URL("./server.mjs", import.meta.url).pathname

test("search input is bounded and encoded", () => {
  const { url, limit } = buildSearchUrl({ query: "video workflow", subreddit: "comfyui", time: "month", limit: 99 })
  assert.equal(limit, 10)
  assert.ok(url.includes("video%20workflow%20subreddit%3Acomfyui"))
  assert.ok(url.includes("t=month"))
  assert.ok(url.includes("sort=relevance"))
  assert.ok(buildSearchUrl({ query: "workflow", sort: "new" }).url.includes("sort=new"))
  assert.throws(() => buildSearchUrl({ query: "workflow", sort: "invalid" }))
  assert.throws(() => buildSearchUrl({ query: "", subreddit: null }), /required/)
  assert.throws(() => buildSearchUrl({ query: "x", subreddit: "bad-name" }), /subreddit/)
  assert.throws(() => buildSearchUrl({ query: "x", time: "forever" }), /time/)
})

test("only HTTPS Reddit comment permalinks are accepted", () => {
  assert.equal(validateThreadUrl("https://www.reddit.com/r/comfyui/comments/abc/title/#comment"), "https://www.reddit.com/r/comfyui/comments/abc/title/")
  assert.ok(validateThreadUrl("https://old.reddit.com/r/comfyui/comments/abc/title/"))
  for (const url of ["https://example.com/r/comfyui/comments/abc", "http://reddit.com/r/comfyui/comments/abc", "https://www.reddit.com/r/comfyui/"]) assert.throws(() => validateThreadUrl(url))
  assert.throws(() => validateThreadUrl("https://name:password@reddit.com/r/comfyui/comments/abc/"))
})

test("lexical fallback and embedding validation are bounded", () => {
  assert.equal(lexicalScore("workflow model", "model workflow"), 1)
  assert.equal(lexicalScore("workflow model", "nothing relevant"), 0)
  const vector = Array.from({ length: 768 }, (_, i) => i === 0 ? 1 : 0)
  assert.equal(assertEmbeddings([{ embedding: vector }], 1)[0][0], 1)
  assert.throws(() => assertEmbeddings([{ embedding: [0] }], 1), /invalid embedding shape/)
  assert.throws(() => assertEmbeddings([{ embedding: Array(768).fill(0) }], 1), /zero embedding/)
})

test("normal browser minimization changes window state only", async () => {
  const calls = []
  const session = {
    send: async (method, args) => { calls.push([method, args]); return { windowId: 42 } },
    detach: async () => { calls.push(["detach"]) },
  }
  await minimizeBrowserWindow({}, { newCDPSession: async () => session })
  assert.deepEqual(calls, [
    ["Browser.getWindowForTarget", undefined],
    ["Browser.setWindowBounds", { windowId: 42, bounds: { windowState: "minimized" } }],
    ["detach"],
  ])
})

test("stdio MCP handshake and all three tool descriptions work", async () => {
  const child = spawn(process.execPath, [SERVER], { stdio: ["pipe", "pipe", "pipe"] })
  const exit = once(child, "exit")
  const lines = []
  readline.createInterface({ input: child.stdout }).on("line", (line) => lines.push(line))
  const send = (message) => child.stdin.write(JSON.stringify(message) + "\n")
  send({ jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2024-11-05" } })
  send({ jsonrpc: "2.0", id: 2, method: "tools/list", params: {} })
  send({ jsonrpc: "2.0", id: 3, method: "tools/call", params: { name: "reddit_status", arguments: {} } })
  send({ jsonrpc: "2.0", id: 4, method: "tools/call", params: { name: "reddit_status", arguments: { check_live: "false" } } })
  const deadline = Date.now() + 10000
  while (lines.length < 4 && Date.now() < deadline) await new Promise((resolve) => setTimeout(resolve, 20))
  child.stdin.end()
  await exit
  assert.equal(lines.length, 4)
  assert.equal(JSON.parse(lines[0]).result.serverInfo.name, "reddit-research")
  const tools = JSON.parse(lines[1]).result.tools
  assert.deepEqual(tools.map((tool) => tool.name), ["reddit_status", "reddit_search", "reddit_read"])
  const status = JSON.parse(JSON.parse(lines[2]).result.content[0].text)
  assert.equal(status.live_check_performed, false)
  assert.doesNotMatch(lines[2], /cookie|token|secret/i)
  assert.equal(JSON.parse(JSON.parse(lines[3]).result.content[0].text).error.code, "INVALID_ARGUMENT")
})

test("cached browser extracts the fixture without Reddit or Ollama access", async () => {
  const { chromium } = await import("playwright-core")
  const { extractPage } = await import("./server.mjs")
  const browserPath = process.env.REDDIT_BROWSER_EXECUTABLE || chromium.executablePath()
  if (!fs.existsSync(browserPath)) {
    console.log("SKIP: cached Chromium revision not installed; no download performed")
    return
  }
  const browser = await chromium.launch({ headless: true, executablePath: browserPath })
  try {
    const page = await browser.newPage()
    await page.route("**/*", (route) => route.abort())
    await page.setContent(fs.readFileSync(new URL("./fixture.html", import.meta.url), "utf8"))
    const raw = await extractPage(page, { question: "Which workflow should I use?", commentBudget: 2, rank: false })
    const rank = async (question, passages) => passages.map((entry) => ({ ...entry, relevance: lexicalScore(question, entry.text) })).sort((a, b) => b.relevance - a.relevance)
    const result = await presentThread(raw, "Which workflow should I use?", 2, "https://www.reddit.com/r/comfyui/comments/example/title/", rank)
    assert.equal(result.title, "How do I load Wan video workflows?")
    assert.equal(result.subreddit, "comfyui")
    assert.equal(result.score, "71")
    assert.equal(result.comments.length, 2)
    assert.equal(result.comments[0].author, "researcher")
    assert.equal(result.evidence.length, 3)
    assert.ok(result.evidence.every((entry) => Number.isFinite(entry.relevance)))
    assert.equal(result.coverage.comment_budget, 2)
    assert.equal(result.coverage.comments_loaded, 3)
    for (const evidence of result.evidence.filter((entry) => entry.kind === "comment")) {
      assert.equal(result.comments[evidence.comment_index].url, evidence.url)
      assert.equal(evidence.text, undefined, "do not duplicate the same comment text in two output fields")
    }
  } finally { await browser.close() }
})

test("login evidence and external blocks are distinguished without attributing fingerprinting", () => {
  const url = "https://www.reddit.com/settings/account"
  const unknown = classifyAccess({ url, httpStatus: 200 })
  assert.equal(unknown.authenticated, null)
  assert.equal(unknown.session_state_present, false)
  assert.equal(classifyAccess({ url, userControl: true, sessionStatePresent: true }).authenticated, true)
  const blocked = classifyAccess({ url, httpStatus: 403, sessionStatePresent: true })
  assert.equal(blocked.access_state, "blocked")
  assert.equal(blocked.authenticated, null)
  assert.equal(blocked.session_state_present, true)
  assert.equal(classifyAccess({ url: "https://www.reddit.com/login/", loginForm: true }).authenticated, false)
  assert.equal(classifyAccess({ url, httpStatus: 401 }).access_state, "login-required")
  assert.equal(classifyAccess({ url, content: true, body: "A comment discusses unusual traffic and verify you are human" }).access_state, "content")
})

test("safe error output never exposes raw browser errors or account values", () => {
  const error = safeFailure(new Error("secret token and cookie value"))
  assert.doesNotMatch(error.content[0].text, /secret token|cookie value/)
  const blocked = safeFailure(new ToolError("BLOCKED", "Access denied", { http_status: 403 }))
  assert.equal(JSON.parse(blocked.content[0].text).error.http_status, 403)
})

test("cached thread content is reranked per question and preserves direct links within an output budget", async () => {
  let fetched = 0
  const raw = {
    title: "Example", post: "Evidence", subreddit: "comfyui", score: "1", date: "2026-11-03", comments_loaded: 2,
    comments: [
      { text: "workflow", url: "https://www.reddit.com/r/comfyui/comments/abc/title/one/", author: "one", direct_comment_link: true },
      { text: "memory", url: "https://www.reddit.com/r/comfyui/comments/abc/title/two/", author: "two", direct_comment_link: true },
    ],
  }
  const load = () => cached("fixture-content", async () => { fetched++; return raw })
  const rank = async (question, passages) => passages.map((entry) => ({ ...entry, relevance: lexicalScore(question, entry.text) })).sort((a, b) => b.relevance - a.relevance)
  const a = await presentThread(await load(), "workflow", 1, "https://www.reddit.com/r/comfyui/comments/abc/title/", rank)
  const b = await presentThread(await load(), "memory", 1, "https://www.reddit.com/r/comfyui/comments/abc/title/", rank)
  assert.equal(fetched, 1)
  assert.equal(a.comments[0].author, "one")
  assert.equal(b.comments[0].author, "two")
  const large = { ...raw, comments_loaded: 40, comments: Array.from({ length: 40 }, () => ({ ...raw.comments[0], text: "x".repeat(1200) })) }
  const limited = await presentThread(large, "x", 40, "https://www.reddit.com/r/comfyui/comments/abc/title/", rank)
  assert.ok(JSON.stringify(limited).length <= 10000)
  assert.equal(limited.coverage.comments_returned, limited.comments.length)
  assert.equal(limited.coverage.truncated_for_output_budget, true)
})
