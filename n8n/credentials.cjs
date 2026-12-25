// What the workflow needs to know that does not belong in a file: written at the start, from the
// environment. The ids are the ones the workflow asks for.
const { OUTSIDE_KEY, OUTSIDE_URL_KEY, MAIL_HOST, MAIL_PORT } = process.env;

const bearer = (key) => ({ name: "Authorization", value: `Bearer ${key}` });
const mail = { host: MAIL_HOST, port: Number(MAIL_PORT), secure: false, disableStartTls: true };

const credentials = [
  ["counterOurKey000", "What we show the counter", "httpHeaderAuth", bearer(OUTSIDE_KEY)],
  ["counterItsKey000", "What the counter shows us", "httpHeaderAuth", bearer(OUTSIDE_URL_KEY)],
  ["counterMail00000", "The shop's mail server", "smtp", mail],
];
console.log(JSON.stringify(credentials.map(([id, name, type, data]) => ({ id, name, type, data }))));
