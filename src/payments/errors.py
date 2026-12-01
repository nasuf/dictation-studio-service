class PaymentError(Exception):
    """A request the payment services refuse. status is the HTTP status to reply with."""
    def __init__(self, message, status):
        super().__init__(message)
        self.message = message
        self.status = status
