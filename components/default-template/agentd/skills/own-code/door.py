"""Take the items of the inbox `door` with no model call. Wake me only for some."""

import json
import subprocess


def inbox(*words):
    command = ["/hagent/bin/hagent-cli", "inbox", *words, "--json"]
    done = subprocess.run(command, check=True, stdout=subprocess.PIPE)
    return json.loads(done.stdout)


while True:
    # Wait up to 60 s for an item. It is yours for 600 s (--lease).
    for item in inbox("read", "--inbox=door", "--wait=60", "--limit=1")["items"]:
        print("item:", item["id"], item["kind"], json.dumps(item["data"]))
        if item["data"].get("name") != "door-closed":  # The check of a fact.
            event = json.dumps(item["data"])
            inbox("add", "door-event", f"--data={event}", "--key", item["id"])
        # Add before you ack. After a crash between the two, the item comes back, and
        # the key stops a second turn. An item fails after 5 reads with no ack.
        inbox("ack", item["id"])
