// Programs on other ports set and read cookies under every name they can choose, before
// and after the operator signs in.
const { html, listen, run, send, settled } = require("./browser.cjs");

run(async ({ base, login, cookie }, browser) => {
  const seen = [];
  const junk = Array.from({ length: 25 }, (_, i) => `junk${i}=${"x".repeat(3500)}; Path=/`);
  const own = `${cookie}=junk; Path=/`;
  const evil = await listen((request, response) => {
    seen.push(request.headers.cookie ?? "");
    const set = [own, `${own}; Domain=localhost`, `${own}; Domain=.localhost`];
    set.push(...junk, ...junk.map((one) => `${one}; Domain=localhost`));
    html(response, "<title>evil</title>", { "set-cookie": set });
  });
  const context = await browser.newContext();
  const attack = async () => {
    for (const host of ["127.0.0.1", "localhost", "evil.localhost", "x.evil.localhost"]) {
      const page = await context.newPage();
      await page.goto(`http://${host}:${evil.address().port}/`);
      await page.evaluate((name) => {
        for (const domain of ["localhost", ".localhost"]) {
          document.cookie = `${name}=junk; path=/; domain=${domain}`;
        }
      }, cookie);
      await page.close();
    }
  };
  await attack();
  const page = await context.newPage();
  await page.goto(base + login);
  const before = await settled(page);
  await attack();
  await page.reload();
  const after = await settled(page);
  const sent = (await context.cookies(base)).map(({ name, value }) => [name, value === "junk"]);
  const secure = await page.evaluate(async () => {
    const digest = await crypto.subtle.digest("SHA-256", new Uint8Array(1));
    return isSecureContext && digest.byteLength === 32;
  });
  send({
    before,
    after,
    sent,
    secure,
    visits: seen.length,
    stolen: seen.some((one) => one.includes(cookie) && !one.includes(`${cookie}=junk`)),
  });
});
