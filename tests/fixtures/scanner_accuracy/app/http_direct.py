import requests


def send():
    return requests.get("https://shipping.example.com/status")
