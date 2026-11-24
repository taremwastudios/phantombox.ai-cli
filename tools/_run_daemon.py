from phantombox.server import start_server
import time

ok, msg = start_server(host="0.0.0.0", port=8443)
print(msg)
try:
    while True:
        time.sleep(1)
except KeyboardInterrupt:
    pass
