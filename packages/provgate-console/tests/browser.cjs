// What the browser tests share: the browser, a hostile server and one JSON line each way.
const http = require("http");
const readline = require("readline");

const lines = readline.createInterface({ input: process.stdin })[Symbol.asyncIterator]();
exports.receive = async () => JSON.parse((await lines.next()).value);
exports.send = (value) => console.log(JSON.stringify(value));

exports.listen = (handler) =>
  new Promise((resolve) => {
    // Large enough for the cookies that cookie_attack.cjs also sends to itself.
    const server = http.createServer({ maxHeaderSize: 1 << 20 }, handler);
    server.listen(0, "127.0.0.1", () => resolve(server));
  });

exports.html = (response, body, headers = {}) => {
  response.writeHead(200, { "content-type": "text/html", ...headers });
  response.end(body);
};

// The page under test (PAGE_SCRIPT in conftest.py) says in its title how it went.
exports.settled = async (page) => {
  await page.waitForFunction(() => document.title.startsWith("session"));
  return { address: page.url(), title: await page.title() };
};

exports.run = async (attack) => {
  const given = await exports.receive();
  const browser = await require(given.playwright).chromium.launch();
  await attack(given, browser);
  await browser.close();
  process.exit(0);
};

process.on("unhandledRejection", (error) => {
  console.error(error);
  process.exit(1);
});
