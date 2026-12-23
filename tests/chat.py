"""A stand-in for the chat app: answers each request as soon as it is asked."""
import threading

from quoravolt import Gate, Queue, Rules


class Chat:
    def __init__(self, queue, word):
        self.queue, self.word, self.asked, self.seen = queue, word, [], threading.Event()

    def ask(self, request):
        self.asked.append(request)
        self.seen.set()
        if self.word:
            self.queue.reply(f"{self.word} {request.code}", user="me", conversation="chat")
        self.queue.wait(request.id, every=0.02)


def make_gate(folder, word="ok", rules=None, seconds=20):
    queue = Queue(folder / "queue.db")
    return Gate(rules or Rules(), queue, approver="me", conversation="chat", seconds=seconds, messenger=Chat(queue, word))
