def made_with(monkeypatch, connector, **defaults):
    # Every instance of this connector a test makes gets these settings unless it gives its own:
    # they are given when a connector is made, so a class attribute would be hidden by the instance's.
    make = connector.__init__

    def init(self, **settings):
        make(self, **{**defaults, **settings})

    monkeypatch.setattr(connector, "__init__", init)
