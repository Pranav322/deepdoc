import requests as transport


def send():
    return transport.get("https://shipping.example.com/status")
