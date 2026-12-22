# Creating Clients

## Python Clients

If you are using Python to create your client, then you are in luck!
The command line client at neuro_san/client/agent_cli.py is a decent example
of how to construct a chat client in Python.

A little deeper under the hood, that agent_cli client uses this class under neuro_san/session
to connect to a server:

Synchronous connection:

* HttpServiceAgentSession

It also uses the DirectAgentSession to call the neuro-san infrastructure as a library.
There are async versions of all of the above as well.

## Connection modes

There are two ways to connect to an agent network:

### HTTP / MCP (client-server)

client → Server → use_direct=True (hardcoded) → in-process → same-server external network (`/name`)
client → Server → http / https → external network on another server (`http://...` / `https://...`)

The client sends requests to a running server. The server runs the agent network and resolves
same-server external networks (tools prefixed with `/`) in-process: it constructs its
`ExternalAgentSessionFactory` with `use_direct=True`, so no HTTP round trip back to itself is made.
External networks referenced by URL are called over http or https, matching the URL's scheme.

`use_direct` is hardcoded to `True` on the server — the client's setting is ignored.

Requires starting the server first:
    ```python
    python -m neuro_san.service.main_loop.server_main_loop
    ```

### Direct (in-process / library call)

client → in-process → use_direct=False → HTTP → external network (needs server, hangs if none)
client → in-process → use_direct=True  → in-process → external network (no server needed)

The agent network runs in the same Python process as the client. No server is needed
for the top-level network. Direct mode is more flexible — but therefore trickier.

The `use_direct` parameter controls how **external networks** are resolved:
* **`use_direct=True`** (default in CLI) — external networks are loaded from the local manifest
  and run in-process. No server needed.
* **`use_direct=False`** — external networks are resolved via HTTP to a running server.
  If no server is running, **it silently hangs** with no error message.

For a working example of an external network, see
[`math_guy_passthrough`](../neuro_san/registries/math_guy_passthrough.hocon),
which delegates to the `/math_guy` external network.

### Setting `use_direct`

**CLI (`agent_cli`):**

```bash
# use_direct=True (default) — no server needed for external networks
python -m neuro_san.client.agent_cli --agent agent_network_designer

# use_direct=False — requires a running server for external networks
python -m neuro_san.client.agent_cli --agent agent_network_designer --local_externals_service
```

**Library API (`AgentSessionFactory`):**

```python
from neuro_san.client.agent_session_factory import AgentSessionFactory
```

```text
# use_direct=True — external networks resolved in-process
session = AgentSessionFactory().create_session("direct", "agent_network_designer", use_direct=True)
 
# use_direct=False — external networks resolved via HTTP (needs server)
session = AgentSessionFactory().create_session("direct", "agent_network_designer", use_direct=False)

Note: The library API currently defaults use_direct to False. This will be changed to True in a future release to match the CLI default. Until then, always pass use_direct=True explicitly when using direct mode without a server.
```

## Other clients

A neuro-san server uses HTTP under the hood. You can check out the protobufs definition of the
API under neuro_san/api/grpc.  The place to start is agent.proto for the service definitions.
The next most important file there is chat.proto for the chat message definitions.

### Text and content blocks

Two fields of a chat message need more than the proto comments say: `text` and `content_blocks`. Every client reads
`text`. Only a client that wants model reasoning, attachments or other block content needs the rest of this section.

A chat message carries its visible text in `text`. When the content says more than that text, such as model reasoning,
images, files, several text blocks, or provider extras like a signature or a text block's phase, the message also
carries `content_blocks`: a `format` string and a `blocks` list. The first format is `langchain_v1`, LangChain's
standard content blocks. `text` always holds the flattened text of the blocks, so a client that does not know the
format can ignore them. A message whose content is a plain string has no `content_blocks` key, so existing clients see
no change.

Today blocks appear on two messages, both under the MAXIMAL chat filter: the AI message of the agent whose model
returned them, and the AGENT_TOOL_RESULT message of a tool that returned them. The final AGENT_FRAMEWORK answer that
MINIMAL clients receive stays text-only for now.

Blocks can also travel back to the server inside `chat_context`. The server restores blocks in a format it knows as
the message content, with exceptions: tool calls, server-tool records, `non_standard` blocks and attachments are
dropped, and reasoning blocks are held back until the message says which provider produced them. When nothing useful
is left, when the blocks do not add up to `text`, or when the format is unknown, the server uses `text`. The
`chat_context` the server returns is text-only today, so this matters only to a client that builds its own history.
Attachments on a new user message are not supported yet: the server reads only its `text`.

### Content block shapes

The blocks are plain JSON objects, each with a `type` key, so no library is needed to read them. In the
`langchain_v1` format these are the shapes a client will see:

```json
{"type": "text", "text": "the answer"}
{"type": "reasoning", "reasoning": "the model's thinking summary"}
{"type": "image", "base64": "<base64 data>", "mime_type": "image/png"}
{"type": "audio", "base64": "<base64 data>", "mime_type": "audio/wav"}
{"type": "file", "base64": "<base64 data>", "mime_type": "application/pdf"}
{"type": "non_standard", "value": {"...": "the provider's own block"}}
```

Today the blocks a model produces are `text` and `reasoning`, with one exception: an Anthropic
`redacted_thinking` block arrives as `non_standard`. Any block may carry provider details in an `extras`
object, such as a thinking signature, and a text block from OpenAI may carry a `phase`. The `image`,
`audio` and `file` shapes are how attachments travel. Today they can only come from a tool that returns
content blocks, on an AGENT_TOOL_RESULT message; models do not produce them yet, and a client cannot send
them yet. Their binary data is a base64 string in `base64` next to a `mime_type`, never raw bytes.
`non_standard` wraps a provider block that has no standard shape, with the provider's original block in
`value`. The complete schema is LangChain's
[standard content blocks](https://docs.langchain.com/oss/python/langchain/messages#message-content).

### Calling the HTTP API from a browser page

A page running in a browser is a client like any other, with two requirements that come from the browser rather than
from neuro-san.

For a cross-origin page, the server must name the page's origin in `AGENT_ALLOW_CORS_ORIGINS`, a comma separated list;
without this setting or the legacy flag below, the browser hides cross-origin responses from the page.

The older `AGENT_ALLOW_CORS_HEADERS` flag is still honored for a deployment that has not moved: set, with no origins
named, it admits every origin and logs a deprecation warning. A named list takes precedence over it.

The second is the content type. Every POST this API takes carries a JSON body, and from a browser the request must say
so:

```javascript
fetch("http://localhost:8080/api/v1/hello_world/streaming_chat", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({user_message: {text: "greetings to the orb"}})
})
```

Without that header, a `fetch()` given a string body sends `Content-Type: text/plain;charset=UTF-8`, and the server
answers `415 Unsupported Media Type` without running the agent. `application/x-www-form-urlencoded` and
`multipart/form-data` are refused the same way, so an HTML form cannot post to the agent API at all.

Those three are the only content types a browser sends without asking the server's permission first, which is why they
are refused: a POST that used one would reach the agent whatever origins are admitted, since the origin list is only
consulted when the browser asks. Requiring JSON makes the browser ask.

This applies to a same-origin page as well, because a browser sends an `Origin` header on every POST, including one
back to the page's own origin.

Nothing else is affected. A process, a client library, a script or another server sends no `Origin` header, so the
rule passes it through whatever content type it sends. The curl examples below send no `Content-Type` at all and work
unchanged.

A deployment with a page that cannot be changed yet can turn the requirement off for the whole service:

```bash
export AGENT_REQUIRE_JSON_CONTENT_TYPE=false
```

It is on by default, and leaving it on is the right end state: with it off, any page a user visits can start an agent
run on a neuro-san their browser can reach.

### Using curl to interact with a neuro-san server

In one window start up a neuro-san server:
    ```python
    python -m neuro_san.service.main_loop.server_main_loop
    ```
In another window, you can interact with this server via curl.

#### Getting an agent's prompt

Specific neuro-san agents are accessed by including the agent name in the route.
To get the hello_world agent's prompt, we do a GET to the function url for the agent:
    ```bash
    curl --request GET --url localhost:8080/api/v1/hello_world/function
    ```
returns:

```json
    {
        "function": {
            "description": "\nI can help you to make a terse announcement.\nTell me what your target audience is, and what
            sentiment you would like to relate.\n"
        }
    }
```

The description field of the function structure is a user-displayable prompt.

#### Communicating with an agent

##### Initial User Request

Using the same principle of specifying the agent name in a route, we can use the hello_world
url to initiate a conversation with an agent with a POST:
    ```bash
    curl --request POST --url localhost:8080/api/v1/hello_world/streaming_chat --data '{
        "user_message": {
            "text": "I approach a new planet and wish to send greetings to the orb."
        }
    }'
    ```

This will result in a stream of a single chat message structure coming back until the processing of the request is finished:

```json
    {
        "response": {
            "type": "AGENT_FRAMEWORK",
            "text": "The announcement \"Hello, world!\" is an apt and concise greeting for the new planet.",
            "chat_context": {
                <blah blah>
            }
        }
    }
```

This response is telling you:

* The message from the hello_world agent network was the typical end "AGENT_FRAMEWORK"-typed message.
  These kinds of messages come from neuro-san itself, not from any particular agent
  within the network.
* The "text" of what came back as the answer - "Hello, world!" with typical extra LLM elaborating text.
* The chat_context that is returned is a structure that helps you continue the conversation.
  For the most part, you can think of this as semi-opaque chat history data.

For a single-shot conversation, this is all you really need to report back to your user.

But if you want to continue the conversation, you will need to pay attention to the chat_context.
What comes back in the chat_context can be fairly large, but for purposes of this conversation,
the details of the content are not as important.

##### Continuing the conversation

In order to continue the conversation, you simply take the value of the last AGENT_FRAMEWORK message's
chat_context and add that to your next streaming_chat request:
    ```bash
    curl --request POST --url localhost:8080/api/v1/hello_world/streaming_chat --data '{
        "user_message": {
            "text": "I approach a new planet and wish to send greetings to the orb."
        },
        "chat_context": {
            <blah blah>
        }
    }'
    ```

... and back comes the next result for your conversation

##### How much history comes back

An agent network can limit the chat history in the chat_context it sends back with
[`max_message_history`](agent_hocon_reference.md#max_message_history). How the limit works:

* The server applies it once per turn, when it builds the chat_context it sends back with the
  answer. It does not shorten what the model sees during that turn. The model sees the shorter
  history on the next turn, when the client sends that chat_context back. A chat_context that a
  client sends in is not trimmed.
* Each user message, agent answer, agent message that calls tools, and tool result counts as one
  message. So a turn that uses tools is longer than a plain question and answer: it holds the user
  message, one message for each round of tool calls, one result for each call, and the answer.
* The messages kept always start at a user message. When the limit cuts through a turn, the part
  of that turn that is left is dropped too. Providers reject a tool result whose call is missing,
  and some models reject a history that starts with an agent message.
* If the limit is smaller than the latest turn, nothing is kept, and the next turn starts with no
  history at all. To always keep the latest turn, set the limit to at least the number of messages
  in the longest turn you expect.

##### Adding Private Data to the User Request

One strength of the neuro-san infrastructure is that you can add private data to the user request.
This can be used to add context to the conversation that is not visible to the chat stream of any agent.
The field you want to fill is called "sly_data". It is a dictionary of key-value pairs that can
be different for each agent.

As above, you can specify the agent name in the route. We will use a different sample agent
called "math_guy" who is a simple calculator agent that takes operands in the sly_data and
the name of the operator in the regular chat stream. The result also comes back in the sly_data:
    ```bash
    curl --request POST --url localhost:8080/api/v1/math_guy/streaming_chat --data '{
        "user_message": {
            "text": "multiply"
        },
        "sly_data": {
            "x": 7,
            "y": 6
        }
    }'
    ```

The response looks like this:

```json
    {
        "response": {
            "type": "AGENT_FRAMEWORK",
            "text": "\"Check sly_data['equals'] for the result\"",
            "chat_context": {
                <blah blah>
            }
            "sly_data": {
                "equals": 42
            }
        }
    }
```
