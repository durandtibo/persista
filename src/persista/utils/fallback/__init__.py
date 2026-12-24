r"""Contain the stand-ins of the optional libraries.

A module of :mod:`persista` imports the stand-in of a library that it
cannot import, so that the module itself can be imported. Using an
attribute of a stand-in raises the "missing package" error.
"""
