#Author-Hans Kellner
#Description-This is an Autodesk Fusion 360 addin that's used for generating Voronoi patterns.
#Copyright (C) 2015-2026 Hans Kellner: https://github.com/hanskellner/Fusion360Voronoi
#MIT License: See https://github.com/hanskellner/Fusion360Voronoi/LICENSE.md

import adsk.core, adsk.fusion, adsk.cam, traceback
import json, tempfile
from urllib.parse import unquote
import math, os

#############################################################################
# global constants

_PALETTE_ID = 'VoronoiPalette'
_PALETTE_TITLE = 'Voronoi Sketch Generator'
_PALETTE_HTML_FILENAME = 'Voronoi.html'
_PALETTE_OK_BUTTON_TEXT = 'Voronoi Editor'

_SOLID_CREATE_PANEL_ID = 'SolidCreatePanel'
_CREATE_VORONOI_CMD_ID = 'createVoronoiCmdId'
_CREATE_VORONOI_CORE_CMD_ID = 'createVoronoiCoreCmdId'

_VALUE_INPUT_ID_WIDTH = 'widthValueInputId'
_VALUE_INPUT_ID_HEIGHT = 'heightValueInputId'

_VALUE_INPUT_ID_WIDTH_PROFILE = 'widthProfileValueInputId'
_VALUE_INPUT_ID_HEIGHT_PROFILE = 'heightProfileValueInputId'
_BOOL_INPUT_ID_APPLY_PROFILE_SIZE = 'applyProfileSizeBoolValueInputId'

_SELECTION_INPUT_ID_TARGET = 'targetSelectionInputId'
_DROPDOWN_INPUT_ID_CONSTRUCTION_PLANE = 'constructionPlaneDropDownInputId'

_CONSTRUCTION_PLANE_XY = "XY Plane"
_CONSTRUCTION_PLANE_XZ = "XZ Plane"
_CONSTRUCTION_PLANE_YZ = "YZ Plane"

#############################################################################
# Global variables

# event handlers to keep them referenced for the duration of the command
_app = adsk.core.Application.cast(None)
_ui = adsk.core.UserInterface.cast(None)

_handlers = []  # event handlers

# Which construction plane to place sketch when a sketch isn't specified
_constructionPlane = _CONSTRUCTION_PLANE_XY

_units = 'cm'   # user specified units

_widthVoronoi = 0      # dimensions to use for voronoi.  Should be in centimeters.
_heightVoronoi = 0

_selectedSketchName = ''
_selectedSketch = None  # direct reference to selected sketch entity

# When a planar face is selected we defer creating the real sketch until the
# diagram is published (geometry created during the dialog's inputChanged event
# isn't committed to the document).  Keep the selected face so we can create the
# sketch - on that face, with the face outline as its profile - at publish time.
_selectedFace = None

# Set to the points that roughly define the selected profile
_profilePoints = []
_profileSketchName = ''
_profileSketch = None   # direct reference to profile's parent sketch entity
_profileOrigin = None
_profileWidth = 0
_profileHeight = 0

_svgFilePath = ''

# Command Inputs
_targetSelectionInput = adsk.core.SelectionCommandInput.cast(None)
_constructionPlaneDropDownInput = adsk.core.DropDownCommandInput.cast(None)
_widthValueCommandInput = adsk.core.ValueCommandInput.cast(None)
_heightValueCommandInput = adsk.core.ValueCommandInput.cast(None)
_widthProfileStringValueCommandInput = adsk.core.StringValueCommandInput.cast(None)
_heightProfileStringValueCommandInput = adsk.core.StringValueCommandInput.cast(None)
_applyProfileSizeBoolValueInput = adsk.core.BoolValueCommandInput.cast(None)

#############################################################################

# Reset some of the variables before dialog appears
def resetState():
    global _profilePoints, _profileSketchName, _profileSketch, _profileOrigin, _profileWidth, _profileHeight, _selectedSketchName, _selectedSketch, _svgFilePath
    global _selectedFace
    _profilePoints = []
    _profileSketchName = ''
    _profileSketch = None
    _profileOrigin = None
    _profileWidth = 0
    _profileHeight = 0
    _selectedSketchName = ''
    _selectedSketch = None
    _svgFilePath = ''
    _selectedFace = None


# Get the selected sketch name; otherwise an empty string
def getSelectedSketchName():
    global _selectedSketch
    _selectedSketch = None
    # Get the selected sketch
    if _targetSelectionInput.selectionCount == 1:
        theSelection = _targetSelectionInput.selection(0)

        if theSelection.entity.objectType == adsk.fusion.Sketch.classType():
            _selectedSketch = theSelection.entity
            return theSelection.entity.name

    # Nothing selected or a profile selected so no sketch name
    return ''

# Returns an array of arrays containing the points for each curve in the profile.
# The curves are ordered so endpoints are equal.
def getProfilePoints(profile):

    outerLoop = None

    # Find the outer loop
    for iLoop in range(profile.profileLoops.count):
        if profile.profileLoops.item(iLoop).isOuter:
            outerLoop = profile.profileLoops.item(iLoop)
            break

    if outerLoop is None:
        return None

    profileCurves = []  # Will contain an array for each curve

    curves = outerLoop.profileCurves
    for iCurve in range(curves.count):
        profileCurves.append([])

        curve = curves.item(iCurve)
        isLine = curve.geometryType == adsk.core.Curve3DTypes.Line3DCurveType

        if isLine:
            line = adsk.core.Line3D.cast(curve.geometry)
            profileCurves[iCurve].append(line.startPoint)
            profileCurves[iCurve].append(line.endPoint)
        else:
            evaluator = curve.geometry.evaluator
            (retVal, startParam, endParam) = evaluator.getParameterExtents()
            (retVal, length) = evaluator.getLengthAtParameter(startParam, endParam)

            num_steps = max(1, length / 0.2)   # step every 2mm
            step = (endParam - startParam) / num_steps

            param = startParam
            while param < endParam:
                (result, pt) = evaluator.getPointAtParameter(param)
                profileCurves[iCurve].append(pt)
                param += step

            if param > endParam:
                (retVal, startPoint, endPoint) = evaluator.getEndPoints()
                profileCurves[iCurve].append(endPoint)

    # ARGH: The curves returned above are not sorted.  Need to sort them.
    return sortProfileCurves(profileCurves)


# Sort an array of point-arrays (one per curve) so that consecutive curves
# share endpoints, reversing point order where needed.
def sortProfileCurves(profileCurves):
    if len(profileCurves) <= 1:
        return profileCurves

    lastCurve = None
    sortedProfileCurves = []

    # Extract each profile curve as it gets added to sorted list
    while len(profileCurves) > 0:
        if lastCurve is None:
            lastCurve = profileCurves[0]
            sortedProfileCurves.append(lastCurve)
            profileCurves.pop(0)
        else:
            # Look for the next path that connects with the last path
            foundMatch = False

            for iCurve in range(len(profileCurves)):
                curve = profileCurves[iCurve]
                lastEndPoint = lastCurve[len(lastCurve)-1]

                # Does this path begin with the end point of last path?
                if lastEndPoint.isEqualTo(curve[0]):
                    sortedProfileCurves.append(curve)
                    lastCurve = curve
                    profileCurves.pop(iCurve)
                    foundMatch = True
                    break   # Drop out of for loop

                elif lastEndPoint.isEqualTo(curve[len(curve)-1]):
                    # Argh - Need to reverse this curves point order
                    curveReversed = []
                    for iPt in range(len(curve)-1, -1, -1):
                        curveReversed.append(curve[iPt])
                    lastCurve = curveReversed
                    sortedProfileCurves.append(lastCurve)
                    profileCurves.pop(iCurve)
                    foundMatch = True
                    break   # Drop out of for loop

            # If not match found then we need to exit search but first copy over path as-is
            if not foundMatch:
                print("Unable to sort profile paths")
                for iCurve in range(len(profileCurves)):
                    sortedProfileCurves.append(profileCurves[iCurve])
                profileCurves = [] # This will drop out of while loop

    return sortedProfileCurves


# Sample the points of a single 3D curve (an edge's geometry), stepping ~2mm
# along non-linear curves.  Returns a list of Point3D in model space.
def sampleCurve3DPoints(curve3D):
    pts = []
    if curve3D.objectType == adsk.core.Line3D.classType():
        line = adsk.core.Line3D.cast(curve3D)
        pts.append(line.startPoint)
        pts.append(line.endPoint)
    else:
        evaluator = curve3D.evaluator
        (retVal, startParam, endParam) = evaluator.getParameterExtents()
        (retVal, length) = evaluator.getLengthAtParameter(startParam, endParam)

        num_steps = max(1, length / 0.2)   # step every 2mm
        step = (endParam - startParam) / num_steps

        param = startParam
        while param < endParam:
            (result, pt) = evaluator.getPointAtParameter(param)
            pts.append(pt)
            param += step

        (retVal, startPoint, endPoint) = evaluator.getEndPoints()
        pts.append(endPoint)
    return pts


# Returns an array of arrays containing the points for each edge of the face's
# outer loop, expressed in the given sketch's coordinate space (so they align
# with where the SVG will be imported).  The curves are ordered so endpoints
# are equal.
def getFacePoints(face, sketch):

    outerLoop = None
    for iLoop in range(face.loops.count):
        if face.loops.item(iLoop).isOuter:
            outerLoop = face.loops.item(iLoop)
            break

    if outerLoop is None:
        return None

    faceCurves = []
    edges = outerLoop.edges
    for iEdge in range(edges.count):
        edge = edges.item(iEdge)
        modelPts = sampleCurve3DPoints(edge.geometry)
        # Convert from model space into the sketch's coordinate space - this is
        # the same space importSVG uses, so the diagram aligns with the face.
        faceCurves.append([sketch.modelToSketchSpace(pt) for pt in modelPts])

    return sortProfileCurves(faceCurves)


# Compute the bbox of the sampled profile points (matches what the JS editor sees).
# Returns (minPoint, width, height) in cm, or None if no points.
# We use this instead of profile.boundingBox because the API bbox can include extents
# that the sampled-point polyline doesn't actually reach (e.g. for arc/spline profile
# segments whose underlying geometry has different parameter extents than the trimmed
# segment), which causes the imported SVG to be offset relative to the cells.
def getProfilePointsBounds(profilePoints):
    if not profilePoints:
        return None
    xmin = ymin = float('inf')
    xmax = ymax = float('-inf')
    hasPoints = False
    for path in profilePoints:
        for pt in path:
            hasPoints = True
            if pt.x < xmin: xmin = pt.x
            if pt.y < ymin: ymin = pt.y
            if pt.x > xmax: xmax = pt.x
            if pt.y > ymax: ymax = pt.y
    if not hasPoints:
        return None
    return (adsk.core.Point3D.create(xmin, ymin, 0), xmax - xmin, ymax - ymin)


def getProfileBounds(profile):

    outerLoop = None

    # Find the outer loop
    for iLoop in range(profile.profileLoops.count):
        if profile.profileLoops.item(iLoop).isOuter:
            outerLoop = profile.profileLoops.item(iLoop)
            break

    if outerLoop is None:
        return None
    else:
        return profile.boundingBox # Return the BBOX for the profile since it's got an outer loop

    """    # Get the combined bbox for the outer loop's curves
    # This is no longer needed.  Also was returning bounds outside profile
    bbox = None
    for iCurve in range(outerLoop.profileCurves.count):
        curve = outerLoop.profileCurves.item(iCurve)
        if bbox == None:
            bbox = curve.boundingBox.copy()
        else:
            bbox.combine(curve.boundingBox)

    return bbox
    """

# Get the selected profile; otherwise None
def getSelectedProfile():
    profile = None
    bbox = None
    name = ''

    if _targetSelectionInput.selectionCount == 1:
        theSelection = _targetSelectionInput.selection(0)

        # REVIEW: Do we need to test for all Profile subclasses?
        if theSelection.entity.objectType == adsk.fusion.Profile.classType():
            profile = theSelection.entity
            name = profile.parentSketch.name
            bbox = getProfileBounds(profile)
            #print("Profile bounds: {0},{1},{2} - {3},{4},{5}".format(bbox.minPoint.x,bbox.minPoint.y,bbox.minPoint.z,bbox.maxPoint.x,bbox.maxPoint.y,bbox.maxPoint.z))

    # Nothing selected or a Sketch selected
    return profile, bbox, name


# Get the selected planar face; otherwise None
def getSelectedFace():
    if _targetSelectionInput.selectionCount == 1:
        entity = _targetSelectionInput.selection(0).entity
        if entity.objectType == adsk.fusion.BRepFace.classType():
            return entity
    return None


# Create a new sketch on the given planar face.  When projectOutline is True the
# face's outline is projected into the sketch so the face shape is present as the
# profile to fill.  Returns the tuple (sketch, points) where points are the
# outer-loop points in the new sketch's coordinate space (or None if they
# couldn't be derived).
def createSketchFromFace(face, projectOutline=True):
    design = _app.activeProduct
    rootComp = design.rootComponent

    sketch = rootComp.sketches.add(face)
    sketch.name = "Voronoi - " + sketch.name

    # Project the face's boundary onto the (coincident) sketch plane so its
    # shape becomes sketch geometry.  Not all faces project cleanly, so this is
    # best-effort - the points below come straight from the face geometry.
    if projectOutline:
        try:
            sketch.project(face)
        except Exception:
            pass

    points = getFacePoints(face, sketch)

    return sketch, points


# HACK: the insert from SVG fixes the curves.  Use this to unfix so that
# they move when their associated points are moved.
def setFixedSketchPoints(sketchCurves, flag):
    for iCurve in range(sketchCurves.count):
        try:
            sketchCurves.item(iCurve).isFixed = flag
        except Exception:
            # Some curves (e.g. projected reference geometry from a selected
            # face) may not allow their fixed state to change.  Skip them so
            # the remaining (imported voronoi) curves are still updated.
            pass


# Combined bbox, in sketch space, of a list of sketch curves.
# Returns (xmin, ymin, xmax, ymax) in cm, or None if there are no curves.
def getCurvesBounds(curves):
    bounds = None
    for curve in curves:
        bbox = curve.boundingBox
        lo, hi = bbox.minPoint, bbox.maxPoint
        if bounds is None:
            bounds = (lo.x, lo.y, hi.x, hi.y)
        else:
            bounds = (min(bounds[0], lo.x), min(bounds[1], lo.y),
                      max(bounds[2], hi.x), max(bounds[3], hi.y))
    return bounds


# True if the curves sit where they would be had importSVG ignored its position
# arguments, i.e. with the top-left of the diagram at the sketch origin rather
# than at (xPos, yPos).
def isImportPositionIgnored(bounds, xPos, yPos, width, height):
    xCenter = (bounds[0] + bounds[2]) / 2
    yCenter = (bounds[1] + bounds[3]) / 2
    xIgnored, yIgnored = width / 2, -height / 2
    distIgnored = math.hypot(xCenter - xIgnored, yCenter - yIgnored)
    distExpected = math.hypot(xCenter - (xIgnored + xPos), yCenter - (yIgnored + yPos))
    return distIgnored < distExpected


# Some Fusion versions (seen in 2707.1.23) ignore the position passed to
# Sketch.importSVG and always import at the sketch origin.  Detect that and move
# the imported curves into place.  Does nothing if the position was honored.
# Returns False if the curves needed to be moved but could not be.
def fixImportPosition(sketch, curves, xPos, yPos, width, height):
    bounds = getCurvesBounds(curves)
    if bounds is None or not isImportPositionIgnored(bounds, xPos, yPos, width, height):
        return True

    entities = adsk.core.ObjectCollection.create()
    for curve in curves:
        entities.add(curve)

    transform = adsk.core.Matrix3D.create()
    transform.translation = adsk.core.Vector3D.create(xPos, yPos, 0)
    try:
        sketch.move(entities, transform)
    except Exception:
        print(traceback.format_exc())

    return not isImportPositionIgnored(getCurvesBounds(curves), xPos, yPos, width, height)


# Send information to the palette. This will trigger an event in the javascript
# within the html so that it can be handled.
# Note that all values are in centimeters (default units)
def sendInitInfoToHTML(palette):

    global _units, _widthVoronoi, _heightVoronoi, _profilePoints

    profile_data = [
        [{"x": f"{pt.x:.4f}", "y": f"{pt.y:.4f}"} for pt in path]
        for path in _profilePoints
    ]
    payload = {"units": _units, "width": str(_widthVoronoi), "height": str(_heightVoronoi), "profile": profile_data}
    palette.sendInfoToHTML('init', json.dumps(payload))


#############################################################################

# Event handler for the inputChanged event.
class VoronoiCommandInputChangedHandler(adsk.core.InputChangedEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        try:
            global _app, _units, _widthVoronoi, _heightVoronoi, _profilePoints, _profileOrigin, _profileWidth, _profileHeight, _profileSketchName, _profileSketch, _selectedSketchName, _constructionPlane
            global _widthValueCommandInput, _heightValueCommandInput, _widthProfileStringValueCommandInput, _heightProfileStringValueCommandInput
            global _selectedFace

            des = adsk.fusion.Design.cast(_app.activeProduct)

            eventArgs = adsk.core.InputChangedEventArgs.cast(args)
            changedInput = eventArgs.input

            if changedInput.id == _SELECTION_INPUT_ID_TARGET:
                # Selection changed - forget any previously selected face.
                _selectedFace = None

                # Either a sketch, a profile, a face, or none selected...
                _selectedSketchName = getSelectedSketchName()
                ( profile, bboxProfile, profileSketchName) = getSelectedProfile()

                # Resolve the profile points + their parent sketch from either a
                # selected profile or, if a face is selected, the face outline.
                profilePoints = None
                profileSketch = None
                profileName = ''

                if profile is not None:
                    profilePoints = getProfilePoints(profile)
                    profileSketch = profile.parentSketch
                    profileName = profileSketchName
                elif _selectedSketchName == '':
                    face = getSelectedFace()
                    if face is not None:
                        # Defer creating the real sketch until publish - geometry
                        # created during inputChanged isn't committed.  Use a
                        # throwaway sketch only to sample the face outline in the
                        # exact coordinate space the real sketch will use.
                        tmpSketch, facePoints = createSketchFromFace(face, projectOutline=False)
                        try:
                            tmpSketch.deleteMe()
                        except Exception:
                            pass
                        if facePoints:
                            _selectedFace = face
                            profilePoints = facePoints
                            # profileSketch stays None - it's created at publish time.

                hasProfile = bool(profilePoints)

                _constructionPlaneDropDownInput.isEnabled = (not hasProfile and _selectedSketchName == '')

                # If we have a profile (from a profile or a face), get dimensions and set in inputs
                if hasProfile:
                    _profilePoints = profilePoints
                    _profileSketchName = profileName
                    _profileSketch = profileSketch

                    # Use the bbox of the actual sampled points (what the JS editor uses)
                    # rather than profile.boundingBox, so that placement on import aligns
                    # with what the user sees in the editor preview.
                    pointsBounds = getProfilePointsBounds(_profilePoints)
                    if pointsBounds is not None:
                        _profileOrigin, widthProfile, heightProfile = pointsBounds
                    elif bboxProfile is not None:
                        widthProfile = bboxProfile.maxPoint.x - bboxProfile.minPoint.x
                        heightProfile = bboxProfile.maxPoint.y - bboxProfile.minPoint.y
                        _profileOrigin = bboxProfile.minPoint
                    else:
                        widthProfile = 0
                        heightProfile = 0
                        _profileOrigin = None

                    _profileWidth = widthProfile
                    _profileHeight = heightProfile

                    # Set the profile width and height input values
                    _widthProfileStringValueCommandInput.value = '{0:.2f} '.format(des.unitsManager.convert(widthProfile, 'cm', _units)) + _units
                    _heightProfileStringValueCommandInput.value = '{0:.2f} '.format(des.unitsManager.convert(heightProfile, 'cm', _units)) + _units
                else:
                    _widthProfileStringValueCommandInput.value = "0.0"
                    _heightProfileStringValueCommandInput.value = "0.0"
                    _profilePoints = []
                    _profileOrigin = None
                    _profileWidth = 0
                    _profileHeight = 0

                _widthProfileStringValueCommandInput.isVisible = hasProfile
                _heightProfileStringValueCommandInput.isVisible = hasProfile
                _applyProfileSizeBoolValueInput.isVisible = hasProfile

            elif changedInput.id == _DROPDOWN_INPUT_ID_CONSTRUCTION_PLANE:
                _constructionPlane = _constructionPlaneDropDownInput.selectedItem.name

            elif changedInput.id == _BOOL_INPUT_ID_APPLY_PROFILE_SIZE:
                # Copy profile size over to voronoi size.  _profileWidth/Height are
                # set (in cm) whenever a profile or a face is selected.
                if _profileWidth > 0 or _profileHeight > 0:
                    _widthValueCommandInput.value = _profileWidth
                    _heightValueCommandInput.value = _profileHeight
                else:
                    _widthValueCommandInput.value = 0
                    _heightValueCommandInput.value = 0

            # Make sure to save these for later as they might have changed
            if _widthValueCommandInput.isValidExpression:
                _widthVoronoi = _widthValueCommandInput.value
            if _heightValueCommandInput.isValidExpression:
                _heightVoronoi = _heightValueCommandInput.value

        except Exception:
            if _ui:
                _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))
        

# Define the event handler for when the command is activated.
class VoronoiCommandActivatedHandler(adsk.core.CommandEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        try:
            resetState()

            global _widthProfileStringValueCommandInput, _heightProfileStringValueCommandInput, _applyProfileSizeBoolValueInput
            _widthProfileStringValueCommandInput.isVisible = False
            _heightProfileStringValueCommandInput.isVisible = False
            _applyProfileSizeBoolValueInput.isVisible = False

        except Exception:
            if _ui:
                _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


# Event handler for the commandExecuted event.
class VoronoiCommandExecuteHandler(adsk.core.CommandEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        try:
            # Create and display the palette.
            palette = _ui.palettes.itemById(_PALETTE_ID)
            if not palette:
                palette = _ui.palettes.add(_PALETTE_ID, _PALETTE_TITLE, _PALETTE_HTML_FILENAME, True, True, True, 1120, 940, True)

                # Float the palette.
                palette.dockingState = adsk.core.PaletteDockingStates.PaletteDockStateFloating

                # HACK: Disallow docking for now since this causes the palette to be lost
                palette.dockingOption = adsk.core.PaletteDockingOptions.PaletteDockOptionsNone
    
                # Add handler to HTMLEvent of the palette.
                onHTMLEvent = MyHTMLEventHandler()
                palette.incomingFromHTML.add(onHTMLEvent)
                _handlers.append(onHTMLEvent)
    
                # Add handler to CloseEvent of the palette.
                onClosed = PaletteCloseEventHandler()
                palette.closed.add(onClosed)
                _handlers.append(onClosed)

                # HACK: On creation, the html in the palette will callback to get the setup information
                # Normally we would send it with sendInfoToHTML.  But that doesn't work on create.
                # It does work on subsequent calls, therefore it's below.

            else:
                palette.isVisible = True

                # HACK: We are doing this here and not in create above since the msg never is
                # received by the browser that first time.  Handled in a html callback.
                sendInitInfoToHTML(palette)

        except Exception:
            if _ui:
                _ui.messageBox('Command executed failed: {}'.format(traceback.format_exc()))


# Event handler for the commandCreated event.
class VoronoiCommandCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self):
        super().__init__()              
    def notify(self, args):
        try:
            # Verify that a Fusion design is active.
            des = adsk.fusion.Design.cast(_app.activeProduct)
            if not des:
                _ui.messageBox('A Fusion design must be active when invoking this command.')
                return

            # Determine units
            global _units
            _units = des.unitsManager.defaultLengthUnits

            # No profile
            global _profileSketchName
            _profileSketchName = ''

            # Setup the command
            cmd = args.command
            cmd.isExecutedWhenPreEmpted = False     # cancel cmd if another is run
            #cmd.helpFile = 'help.html'

            global _targetSelectionInput, _constructionPlaneDropDownInput, _widthValueCommandInput, _heightValueCommandInput
            global _widthProfileStringValueCommandInput, _heightProfileStringValueCommandInput, _applyProfileSizeBoolValueInput

            # Define the inputs.
            cmdInputs_ = cmd.commandInputs

            _targetSelectionInput = cmdInputs_.addSelectionInput(_SELECTION_INPUT_ID_TARGET, 'Sketch, Profile, or Face', 'Select a sketch, profile, or planar face to place the Voronoi')
            _targetSelectionInput.addSelectionFilter('Sketches')
            _targetSelectionInput.addSelectionFilter('Profiles')
            _targetSelectionInput.addSelectionFilter('PlanarFaces')
            _targetSelectionInput.setSelectionLimits(0,1)

            _constructionPlaneDropDownInput = cmdInputs_.addDropDownCommandInput(_DROPDOWN_INPUT_ID_CONSTRUCTION_PLANE, 'Construction Plane', adsk.core.DropDownStyles.TextListDropDownStyle)
            _constructionPlaneDropDownInput.listItems.add(_CONSTRUCTION_PLANE_XY, (_constructionPlane == _CONSTRUCTION_PLANE_XY))
            _constructionPlaneDropDownInput.listItems.add(_CONSTRUCTION_PLANE_XZ, (_constructionPlane == _CONSTRUCTION_PLANE_XZ))
            _constructionPlaneDropDownInput.listItems.add(_CONSTRUCTION_PLANE_YZ, (_constructionPlane == _CONSTRUCTION_PLANE_YZ))

            # Create default values in document units
            _default_sizes = {
                'in': ('6.0 in',   '4.0 in'),
                'ft': ('0.5 ft',   '0.333 ft'),
                'mm': ('150.0 mm', '100.0 mm'),
            }
            _w_str, _h_str = _default_sizes.get(_units, ('15.0 cm', '10.0 cm'))
            value_width  = adsk.core.ValueInput.createByString(_w_str)
            value_height = adsk.core.ValueInput.createByString(_h_str)

            _widthValueCommandInput = cmdInputs_.addValueInput(_VALUE_INPUT_ID_WIDTH, 'Width', _units, value_width) # adsk.core.ValueInput.createByReal(25.0))
            _heightValueCommandInput = cmdInputs_.addValueInput(_VALUE_INPUT_ID_HEIGHT, 'Height', _units, value_height) # adsk.core.ValueInput.createByReal(20.0))

            global _widthVoronoi, _heightVoronoi
            _widthVoronoi = _widthValueCommandInput.value
            _heightVoronoi = _heightValueCommandInput.value

            _widthProfileStringValueCommandInput = cmdInputs_.addStringValueInput(_VALUE_INPUT_ID_WIDTH_PROFILE, 'Profile Width')
            _widthProfileStringValueCommandInput.isReadOnly = True
            _widthProfileStringValueCommandInput.isVisible = False

            _heightProfileStringValueCommandInput = cmdInputs_.addStringValueInput(_VALUE_INPUT_ID_HEIGHT_PROFILE, 'Profile Height')
            _heightProfileStringValueCommandInput.isReadOnly = True
            _heightProfileStringValueCommandInput.isVisible = False

            _applyProfileSizeBoolValueInput = cmdInputs_.addBoolValueInput(_BOOL_INPUT_ID_APPLY_PROFILE_SIZE, 'Use Profile Size', False, './/resources//CopyProfileSize')
            _applyProfileSizeBoolValueInput.isVisible = False

            # Change the OK button text to indicate we will show the voronoi editor palette
            cmd.okButtonText = _PALETTE_OK_BUTTON_TEXT

            # Setup event handlers
            onExecute = VoronoiCommandExecuteHandler()
            cmd.execute.add(onExecute)
            _handlers.append(onExecute)
            
            onInputChanged = VoronoiCommandInputChangedHandler()
            cmd.inputChanged.add(onInputChanged)
            _handlers.append(onInputChanged)

            onActivate = VoronoiCommandActivatedHandler()
            cmd.activate.add(onActivate)
            _handlers.append(onActivate)
        except Exception:
            _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


# Event handler for the palette close event.
class PaletteCloseEventHandler(adsk.core.UserInterfaceGeneralEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        try:
            #_ui.messageBox('Close button was clicked.')
            pass
        except Exception:
            if _ui:
                _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


# Event handler for the palette HTML event.
class MyHTMLEventHandler(adsk.core.HTMLEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        try:
            global _svgFilePath

            htmlArgs = adsk.core.HTMLEventArgs.cast(args)            
            data = json.loads(htmlArgs.data)

            # This handler can receive the return value from the JS fusionJavaScriptHandler() call.
            # If the action value isn't present then ignore this call.
            if data == '' or not 'action' in data:
                return
            
            theAction = data['action']
            theArgs = data['arguments']

            # Sent when the palette has been loaded and initialized
            if theAction == 'started':

                # Return information to the palette. This can then be handled by the palette JS code
                # NOTE: This isn't working.  On the JS side the value is a Promise object???
                #htmlArgs.returnData = '{{"sketchName": "{0}","units": "{1}"}}'.format(selectedSketchName, _units)

                # HACK: We are doing this here and not in create above since the msg never is
                # received by the browser that first time.
                # Send information to the palette. This will trigger an event in the javascript
                # within the html so that it can be handled.

                palette = _ui.palettes.itemById(_PALETTE_ID)
                if palette:
                    sendInitInfoToHTML(palette)

            # Sent when the palette should be closed
            elif theAction == 'close':
                palette = _ui.palettes.itemById(_PALETTE_ID)
                if palette:
                    palette.isVisible = False

            # Sent when the voronoi should be published/added to a sketch
            elif theAction == 'publish':
                
                palette = _ui.palettes.itemById(_PALETTE_ID)
                if palette:
                    palette.isVisible = False

                    svgStr = unquote(theArgs['svg'])

                    # Save the SVG to a temp file            
                    fp = tempfile.NamedTemporaryFile(mode='w', suffix='.svg', delete=False)
                    fp.write(svgStr)
                    fp.close()
                    _svgFilePath = fp.name
                    print ("Generated temporary SVG file: " + _svgFilePath)

                    # Get the command definition for the create voronoi core command which
                    # will do the work.
                    createVoronoiCoreCmdDef = _ui.commandDefinitions.itemById(_CREATE_VORONOI_CORE_CMD_ID)
                    if createVoronoiCoreCmdDef is not None:
                        namedValues = adsk.core.NamedValues.create()
                        namedValues.add('svgFilePath', adsk.core.ValueInput.createByString(_svgFilePath))
                        createVoronoiCoreCmdDef.execute(namedValues)
                    else:
                        if _ui:
                            _ui.messageBox('Failed to find the CreateVoronoi command definition.')
        except Exception:
            if _ui:
                _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


# Event handler for the commandCreated event.
class CreateVoronoiCommandCreatedEventHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        eventArgs = adsk.core.CommandCreatedEventArgs.cast(args)
        cmd = eventArgs.command

        # Connect to the execute event.
        onExecute = CreateVoronoiCommandExecuteHandler()
        cmd.execute.add(onExecute)
        _handlers.append(onExecute)


# Event handler for the execute event.
class CreateVoronoiCommandExecuteHandler(adsk.core.CommandEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        eventArgs = adsk.core.CommandEventArgs.cast(args)

        global _app, _svgFilePath, _selectedSketchName, _selectedSketch, _constructionPlane
        global _profileOrigin, _profileWidth, _profileHeight, _profileSketchName, _profileSketch, _heightVoronoi, _widthVoronoi
        global _selectedFace

        if _svgFilePath == '':
            print("ERROR: Missing the SVG filepath")
            return ()

        # Get the specified sketch or create one if none found
        design = _app.activeProduct
        rootComp = design.rootComponent

        theSketch = None

        if _selectedSketch is not None:
            theSketch = _selectedSketch
        elif _profileSketch is not None:
            theSketch = _profileSketch
        elif _selectedFace is not None:
            # Create the sketch on the selected face now (deferred from the
            # dialog) with the face outline projected in as its profile.
            theSketch, facePoints = createSketchFromFace(_selectedFace)
            # Recompute the placement origin in the new sketch's coordinate
            # space so the diagram lands on the face shape.
            faceBounds = getProfilePointsBounds(facePoints) if facePoints else None
            if faceBounds is not None:
                _profileOrigin, _profileWidth, _profileHeight = faceBounds

        if theSketch is None:
            # Which plane if no sketch?
            # xYConstructionPlane, xZConstructionPlane, yZConstructionPlane
            plane = rootComp.xYConstructionPlane
            if _constructionPlane == _CONSTRUCTION_PLANE_XZ:
                plane = rootComp.xZConstructionPlane
            elif _constructionPlane == _CONSTRUCTION_PLANE_YZ:
                plane = rootComp.yZConstructionPlane

            theSketch = rootComp.sketches.add(plane)
            theSketch.name = "Voronoi - " + theSketch.name

        theSketch.isComputeDeferred = True  # Help to speed up import

        xPos = 0
        yPos = 0

        if _profileOrigin is not None:
            xPos = _profileOrigin.x
            # When inserting into a profile or face, align to the sampled bounds
            # (the same bounds used by the editor preview), not the dialog size.
            yPos = _profileOrigin.y + (_profileHeight if _profileHeight > 0 else _heightVoronoi)
            #print("Profile XY Orig = {0},{1}".format(xPos, yPos))
        else:
            yPos = _heightVoronoi

        # Remember what is already in the sketch so the imported curves can be found.
        existingCurves = [curve for curve in theSketch.sketchCurves]

        # import the temp svg file into the sketch.
        retValue = theSketch.importSVG(_svgFilePath, xPos, yPos, 1)    # (filePath, xPos, yPos, scale)

        try:
            os.unlink(_svgFilePath)
        except OSError:
            pass
        
        # Check if the import was successful
        if not retValue:
            if _ui:
                _ui.messageBox('Failed to import the Voronoi.  Unable to continue.')
        else:
            # HACK: the insert from SVG can add contraints to fix the curves.  Unfix so that
            # they are are movable.
            setFixedSketchPoints(theSketch.sketchCurves, False)

        theSketch.isComputeDeferred = False

        if retValue:
            importedCurves = [curve for curve in theSketch.sketchCurves if curve not in existingCurves]
            width = _profileWidth if _profileWidth > 0 else _widthVoronoi
            height = _profileHeight if _profileHeight > 0 else _heightVoronoi
            if not fixImportPosition(theSketch, importedCurves, xPos, yPos, width, height) and _ui:
                unitsMgr = design.unitsManager
                _ui.messageBox('The Voronoi was created at the sketch origin and could not be moved into place.\n\n'
                    'To position it, move its curves by X = {} and Y = {}.'.format(
                        unitsMgr.formatInternalValue(xPos, _units, True),
                        unitsMgr.formatInternalValue(yPos, _units, True)))
 
def run(context):
    try:
        global _ui, _app
        _app = adsk.core.Application.get()
        _ui  = _app.userInterface

        # Add a command that displays the panel.
        createVoronoiCmdDef = _ui.commandDefinitions.itemById(_CREATE_VORONOI_CMD_ID)
        if not createVoronoiCmdDef:
            createVoronoiCmdDef = _ui.commandDefinitions.addButtonDefinition(_CREATE_VORONOI_CMD_ID, 'Voronoi Sketch Generator', 'Generates a voronoi sketch\n', './/resources')
            createVoronoiCmdDef.toolClipFilename = './/resources//voronoi-tooltip.png'
            
            # Connect to Command Created event.
            onCommandCreated = VoronoiCommandCreatedHandler()
            createVoronoiCmdDef.commandCreated.add(onCommandCreated)
            _handlers.append(onCommandCreated)
        
        # Add a command that will create the Voronoi.
        createVoronoiCoreCmdDef = _ui.commandDefinitions.itemById(_CREATE_VORONOI_CORE_CMD_ID)
        if not createVoronoiCoreCmdDef:
            createVoronoiCoreCmdDef = _ui.commandDefinitions.addButtonDefinition(_CREATE_VORONOI_CORE_CMD_ID, 'Create Voronoi', 'Creates the voronoi sketch\n', './/resources')
            
            # Connect to Command Created event.
            onCommandCreated = CreateVoronoiCommandCreatedEventHandler()
            createVoronoiCoreCmdDef.commandCreated.add(onCommandCreated)
            _handlers.append(onCommandCreated)
        
        # Get the CREATE panel in the MODEL workspace. 
        createPanel = _ui.allToolbarPanels.itemById(_SOLID_CREATE_PANEL_ID)

        # Add button to the panel
        btnControl = createPanel.controls.itemById(_CREATE_VORONOI_CMD_ID)
        if not btnControl:
            btnControl = createPanel.controls.addCommand(createVoronoiCmdDef)

            # Make the button available in the panel.
            btnControl.isPromotedByDefault = True
            btnControl.isPromoted = True
        
        if context['IsApplicationStartup'] is False:
            _ui.messageBox('The "Voronoi Sketch Generator" command has been added\nto the SOLID->CREATE panel dropdown of the DESIGN workspace.\n\nTo run the command, select the SOLID->CREATE dropdown\nthen select "Voronoi Sketch Generator".')
    except Exception:
        #pass
        if _ui:
            _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


def stop(context):
    try:
        # Delete the palette created by this add-in.
        palette = _ui.palettes.itemById(_PALETTE_ID)
        if palette:
            palette.deleteMe()
            
        # Delete controls and associated command definitions created by this add-ins
        createPanel = _ui.allToolbarPanels.itemById(_SOLID_CREATE_PANEL_ID)
        
        btnControl = createPanel.controls.itemById(_CREATE_VORONOI_CMD_ID)
        if btnControl:
            btnControl.deleteMe()
        
        cmdDef = _ui.commandDefinitions.itemById(_CREATE_VORONOI_CMD_ID)
        if cmdDef:
            cmdDef.deleteMe() 
        
        cmdDef = _ui.commandDefinitions.itemById(_CREATE_VORONOI_CORE_CMD_ID)
        if cmdDef:
            cmdDef.deleteMe()
        _handlers.clear()
    except Exception:
        if _ui:
            _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))