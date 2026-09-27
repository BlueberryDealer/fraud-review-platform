"""Entry point for the analyst workspace application."""


def create_workspace_app(**settings):
    from analyst_workspace import create_workspace_app as factory
    return factory(**settings)
