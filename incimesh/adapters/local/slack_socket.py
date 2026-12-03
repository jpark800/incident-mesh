"""Slack button clicks through Socket Mode, so the local server needs no public URL."""

from collections.abc import Callable
from typing import Any

from slack_sdk.socket_mode import SocketModeClient
from slack_sdk.socket_mode.response import SocketModeResponse

from incimesh.adapters.slack import SlackClient

Click = Callable[[str, str, str], str | None]
"""Handles a click: (Slack user ID, action ID, incident ID) to why it was refused, or None."""


def listener(click: Click, web: SlackClient) -> Callable[[Any, Any], None]:
    """Acknowledges each interactive request to Slack, then handles its button clicks. A refused
    click is explained to the person who made it alone."""

    def receive(socket: Any, request: Any) -> None:
        """`request` is a `SocketModeRequest`, whose payload the SDK leaves untyped."""
        if request.type != "interactive":
            return
        socket.send_socket_mode_response(SocketModeResponse(envelope_id=request.envelope_id))
        payload: dict[str, Any] = request.payload
        if payload.get("type") != "block_actions":
            return
        user = payload["user"]["id"]
        for action in payload["actions"]:
            refused = click(user, action["action_id"], action["value"])
            if refused is not None:
                web.chat_postEphemeral(channel=payload["channel"]["id"], user=user, text=refused)

    return receive


def connect(app_token: str, web: Any, click: Click) -> SocketModeClient:
    """Open the Socket Mode connection. `web` is the `slack_sdk.WebClient` that posts messages."""
    socket = SocketModeClient(app_token=app_token, web_client=web)
    socket.socket_mode_request_listeners.append(listener(click, web))
    socket.connect()
    return socket
