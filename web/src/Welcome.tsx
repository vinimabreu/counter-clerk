import { Row } from "./Case";

/** The counter before anybody has written: what this is, and what to try. */
export function Welcome({ live, mail, form }: { live: boolean; mail: boolean; form: boolean }) {
  return (
    <article className="case welcome" aria-labelledby="welcome">
      <div className="paper">
        <h2 id="welcome">You are on both sides of this counter</h2>
        <p className="lead">
          As the customer, you write to the shop and an AI assistant answers. As the shop, you
          decide every refund, and you can take over any conversation.
        </p>
        <dl className="facts">
          <Row name="To try it">Be Dana, ask for the refund, then approve it here.</Row>
          {mail && (
            <Row name="By email">Switch the customer to Email. It lands in the same list.</Row>
          )}
          {form && (
            <Row name="By web form">
              Switch to Form. An n8n workflow brings it in, and emails the answer back.
            </Row>
          )}
          <Row name="The assistant">
            {live
              ? "Claude, answering live. It can look things up and ask for a refund, never pay one."
              : "Claude. It has no live answers left for today, so it uses recorded ones."}
          </Row>
          <Row name="The shop">Fictional, like every person, brand and order in it.</Row>
          <Row name="Your copy">No other visitor sees it, and it is erased after a day.</Row>
          <Row name="What you type">
            Goes to Anthropic, the company behind Claude. Leave personal details out.
          </Row>
        </dl>
      </div>
    </article>
  );
}
