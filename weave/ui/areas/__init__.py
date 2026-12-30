"""The bridge, one area of the window at a time.

QML talks to one object, which is `Bridge` in `ui/bridge.py`. What that object
does for one area of the window is written down in one file here, and `Bridge`
is made of all of them. An area may call another through `self`, since they end
up as one object, but no name may be in two of them: the second would silently
stand in for the first.

State only one area uses is set up in that area, in its `_set_up_` method.
State several share is set up in the constructor of `Bridge`.
"""
