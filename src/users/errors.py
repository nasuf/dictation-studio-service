class UserError(Exception):
    """A request the users services refuse. status is the HTTP status to reply with."""
    def __init__(self, message, status):
        super().__init__(message)
        self.message = message
        self.status = status
