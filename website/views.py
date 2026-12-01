from .forms import *
from .models import *

from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.tokens import default_token_generator
from django.contrib.gis import geos
from django.contrib.gis.db.models.functions import Area, Transform
from django.contrib.gis.geos import Polygon
from django.contrib.gis.measure import D
from django.core import serializers
from django.core.files import File
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.mail import send_mail
from django.core.paginator import Paginator
from django.db.models import OuterRef, Subquery, Value, CharField, Q, F, Count, Max, IntegerField, Sum
from django.db.models.functions import Coalesce
from django.forms import modelform_factory
from django.http import JsonResponse, HttpResponse, Http404, HttpResponseBadRequest
from django.shortcuts import render, get_object_or_404, redirect
from django.template.loader import render_to_string, get_template
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from django.utils.safestring import mark_safe
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _
from django.utils.html import format_html
from django.views.decorators.csrf import csrf_exempt

import folium
import io
import os
import pandas as pd
import random
import secrets
import shutil
import string
import sys
import urllib.request, json 
import uuid
import wikipediaapi
import xml.etree.ElementTree as ET
import zipfile
import time
import math

from PIL import Image, ImageOps
from PIL.ExifTags import TAGS, GPSTAGS
from folium.plugins import Fullscreen
from openpyxl import Workbook
from openpyxl.styles import Font

# Quick debugging, sometimes it's tricky to locate the PRINT in all the Django 
# output in the console, so just using a simply function to highlight it better
def p(text):
    print("----------------------")
    print(text)
    print("----------------------")

OTHER_CHARACTERISTICS = ["Time (flowering)", "Name", "Colour (flower)", "Form", "Link"]

COLOR_SCHEMES = {
    "moc": ["#144d58","#a6cee3","#33a02c","#b2df8a","#e31a1c","#fb9a99","#ff7f00","#fdbf6f","#6a3d9a","#cab2d6","#b15928","#ffff99"],
    "accent": ["#7fc97f","#beaed4","#fdc086","#ffff99","#386cb0","#f0027f","#bf5b17","#666666"],
    "dark": ["#1b9e77","#d95f02","#7570b3","#e7298a","#66a61e","#e6ab02","#a6761d","#666666"],
    "pastel": ["#fbb4ae","#b3cde3","#ccebc5","#decbe4","#fed9a6","#ffffcc","#e5d8bd","#fddaec","#f2f2f2"],
    "set": ["#e41a1c","#377eb8","#4daf4a","#984ea3","#ff7f00","#ffff33","#a65628","#f781bf","#999999"],
    "dozen": ["#8dd3c7","#ffffb3","#bebada","#fb8072","#80b1d3","#fdb462","#b3de69","#fccde5","#d9d9d9","#bc80bd","#ccebc5","#ffed6f"],
    "green": ["#005824", "#238b45", "#41ae76", "#66c2a4", "#99d8c9", "#ccece6", "#e5f5f9", "#f7fcfd"],
    "blue": ["#084594", "#2171b5", "#4292c6", "#6baed6", "#9ecae1", "#c6dbef", "#deebf7","#f7fbff"],
    "purple": ["#3f007d", "#54278f", "#6a51a3", "#807dba", "#9e9ac8", "#bcbddc", "#dadaeb", "#efedf5", "#fcfbfd"],
    "red": ["#7f0000", "#b30000", "#d7301f", "#ef6548", "#fc8d59", "#fdbb84", "#fdd49e", "#fee8c8", "#fff7ec"],
}

# This needs adjustment for multi-lingual sites but for now it works
LANGUAGE_ID = 1

# This fetches the site the user is on
def get_site(request):
    try:
        if request.COOKIES.get("site"):
            return Site.objects.get(pk=request.COOKIES.get("site"))
        else:
            url = request.META.get("HTTP_HOST")
            url = url.lower()
            return Site.objects.get(url=url)
    except:
        return None

# This checks to make sure the garden either belongs to the logged-in user, or the user has the right cookie set
def get_garden(request, id, silent_fail=False):
    if request.user.is_authenticated:
        garden = Garden.objects_unfiltered.filter(pk=id, user=request.user)
        if not garden and request.user.is_staff and id:
            garden = Garden.objects_unfiltered.filter(pk=id)
        if garden:
            garden = garden[0]
            if garden.id != request.COOKIES.get("garden_id"):
                # Some cookie id is set, but the user accesses an URL with another
                # garden in the <id> of the url. That is valid if the user has access so we
                # must simply update the cookie to reflect this. See gardencookie middleware.
                request._set_garden_cookie = True
                request._garden_uuid = garden.uuid
                request._garden_id = garden.id
            return garden
    if "garden_id" in request.COOKIES and "garden_uuid" in request.COOKIES:
        garden = Garden.objects_unfiltered.filter(pk=request.COOKIES.get("garden_id"), is_user_created=True, user__isnull=True, uuid=request.COOKIES["garden_uuid"])
        if garden:
            return garden[0]

    # If validation failed, let's remove the cookies
    request._delete_garden_cookie = True

    if not silent_fail:
        if id == 0:
            pass
        elif not request.user.is_authenticated:
            messages.warning(request, f"Please <a href='/account/login/?next={request.path}'>log in</a> to access your saved gardens.")
        else:
            messages.warning(request, f"This garden is not found.")

    return None

# To show the corridor by blacking out everything that is NOT the corridor, we need to 
# get the 'inversed' coordinates and blacken those out. This function returns exactly that.
def get_corridor_mask(site):
    mask = None
    if site.corridor:
        corridor = ReferenceSpace.objects.filter(source=site.corridor)
        if corridor:
            corridor = corridor[0]
            world = Polygon.from_bbox((-180, -90, 180, 90))
            mask = world.difference(corridor.geometry)
    return mask

# We calculate the various scores for a garden here
def get_garden_score(garden, status):

    # For current gardens, only check PRESENT species. For future gardens, we want all plants (present+future)
    if status == "PRESENT":
        species = Species.objects.filter(garden_plants__garden=garden, garden_plants__status=status)
        q_filter = Q(feature__species__garden_plants__garden_id=garden.id, feature__species__garden_plants__status=status)
    else:
        species = Species.objects.filter(garden_plants__garden=garden)
        q_filter = Q(feature__species__garden_plants__garden_id=garden.id)

    veg_type = garden.vegetation_type
    scores = {}
    total = 0

    if not species:
        return None

    # For species composition we check how many locally indigenous species are present, 
    # and reduce points for invasives
    locally_indigenous = species.filter(vegetation_types=veg_type).count()
    score = min(locally_indigenous, veg_type.minimum_species)*veg_type.score_per_species
    scores[_("Species composition")] = int(score)
    total += score

    # For structural diversity we check how many of the criteria are met
    all_criteria = DiversityCriteria.objects.filter(vegetation_type=garden.vegetation_type).count()
    criteria_met = DiversityCriteria.objects.filter(vegetation_type=garden.vegetation_type).annotate(
        species_count=Count(
            "feature__species",
            filter=q_filter,
            distinct=True
        )
    ).filter(species_count__gte=F("quantity")).count()

    score = int((criteria_met/all_criteria)*100)
    scores[_("Structural diversity")] = score
    total += score

    for each in garden.targets.all():
        score = 0

        # Let's see if there are enough plants for this animal species
        if each.meta_data.get("score_minimum_species"):
            number_of_species = species.filter(features__in=each.features.all()).count()
            score = number_of_species/int(each.meta_data.get("score_minimum_species"))*100
            if score > 100:
                score = 100
            if each.meta_data.get("score_minimum_flowering"):
                score = score/2 # Weight is only 50% if we have a second parameter

        # Let's see if there are enough flowering plants
        if each.meta_data.get("score_minimum_flowering"):

            score_minimum_flowering = int(each.meta_data.get("score_minimum_flowering"))
            success_count = 12
            for month in range(1, 13):
                flowering_count = species.filter(flowering__contains=[month]).distinct().count()
                if flowering_count < score_minimum_flowering:
                    success_count -= 1
            if each.meta_data.get("score_minimum_flowering"):
                score += ((success_count/12)*100) / 2 # Weight is 50%
            else:
                score += (success_count/12)*100

        scores[each.name] = int(score)
        total += score

    scores["total"] = int(total)

    return scores


# For a default log entry where we take the user and url from request
def log_action(request, action, name):
    Log.objects.create(action=action, name=name, url=request.get_full_path(), user=request.user)

# This function helps clean info added by the quill editor
def quill_cleanup(content):
    if not content:
        return ""
    string_to_remove = [
        ' rel="noopener noreferrer" target="_blank"',
        '<p><br></p>',
        '<p></p>',
        '<ol><li data-list="bullet"><span class="ql-ui" contenteditable="false"></span><br></li></ol>',
    ]
    for each in string_to_remove:
        content = content.replace(each, "")
    return content

# END OF REUSED VIEWS

# START OF REGULAR views
def index(request):

    site = get_site(request)
    context = {
        "hide_bottom_planner_menu": True,
        "gardens": Garden.objects.filter(is_active=True, site=site),

        # Remove padding on the right so the image sticks to the side
        "replace_main_classes": "rounded-lg bg-white pl-5 pb-20 shadow-sm sm:pl-6",
    }

    if "nav" in site.meta_data:
        nav = site.meta_data["nav"]
        return render(request, f"{nav}/index.html", context)

def design(request):
    return render(request, "design.html")

def map(request, id):
    info = get_object_or_404(Document, pk=id)
    site = get_site(request)
    spaces = info.spaces.all()

    features = []
    if info.spaces.all().count() == 1:
        # If this is only associated to a single space then we show that one
        space = info.spaces.all()[0]

    if spaces.count() > 500 and "show_all_spaces" not in request.GET:
        space_count = spaces.count()
        spaces = spaces[:500]

    simplify_factor = None
    geom_type = None

    size = 0
    # If the file is larger than 20/10/5MB, then we simplify
    if not "show_full" in request.GET:
        if size > 1024*1024*20:
            simplify_factor = 0.05
        elif size > 1024*1024*10:
            simplify_factor = 0.02
        elif size > 1024*1024*5:
            simplify_factor = 0.001

    colors = ["green", "blue", "red", "orange", "brown", "navy", "teal", "purple", "pink", "maroon", "chocolate", "gold", "ivory", "snow"]
    color_features = {}

    count = 0
    legend = {}
    show_individual_colors = False
    dataviz = Dataviz.objects.filter(shapefile=info, site=site)
    properties = None
    if dataviz:
        properties = dataviz[0]
        if properties.colors and properties.colors["option"] == "single":
            # One single color for everything on the map
            show_individual_colors = False
            color = properties.colors["color"]
        elif properties.colors and properties.colors["option"] == "assigned":
            # Colors are assigned by particular features, so we check what feature that is and we store the json with the associated colors
            show_individual_colors = True
            color_features = properties.colors["features"]
            get_feature = properties.colors["set_feature"]
        else:
            # Each space has an individual color
            show_individual_colors = True
    else:
        show_individual_colors = True

    # Awaiting embedding of SCHEME
    if show_individual_colors and False:
        s = properties["scheme"]
        colors = COLOR_SCHEMES[s]

    for each in spaces:
        geom_type = each.geometry.geom_type
        if simplify_factor:
            geo = each.geometry.simplify(simplify_factor)
        else:
            geo = each.geometry

        url = each.get_absolute_url()

        # If we need separate colors we'll itinerate over them one by one
        if show_individual_colors:
            if color_features:
                relevant_feature = each.meta_data["features"][get_feature]
                if relevant_feature in color_features:
                    color = color_features[relevant_feature]
                else:
                    color = "purple"
            else:
                try:
                    color = colors[count]
                    count += 1
                except:
                    color = colors[0]
                    count = 0
            legend[color] = each.name

        content = ""
        content = content + f"<a href='{url}'>View details</a>"

        try:
            features.append({
                "type": "Feature",
                "geometry": json.loads(geo.json),
                "properties": {
                    "name": str(each),
                    "id": each.id,
                    "content": content,
                    "color": color if color else "",
                },
            })
        except Exception as e:
            messages.error(request, f"We had an issue reading one of the items which had an invalid geometry ({each}). Error: {str(e)}")

    data = {
        "type":"FeatureCollection",
        "features": features,
        "geom_type": geom_type,
    }

    context = {
        "info": info,
        "load_map": True,
        "load_leaflet_item": True,
        "load_datatables": True,
        "data": data,
        "properties": properties,
        "show_individual_colors": show_individual_colors,
        "colors": colors,
        "features": features,
        "mapstyle": properties.mapstyle if properties else None,
        "corridor_mask": get_corridor_mask(site),
    }

    return render(request, "map.html", context)

def space(request, id):
    info = get_object_or_404(ReferenceSpace, pk=id)
    geo = info.geometry

    if "download" in request.POST:
        response = HttpResponse(geo.geojson, content_type="application/json")
        response["Content-Disposition"] = f"attachment; filename=\"{info.name}.geojson\""
        return response

    map = folium.Map(
        location=[info.geometry.centroid[1], info.geometry.centroid[0]],
        zoom_start=14,
        scrollWheelZoom=False,
        attr="Mapbox",
    )

    folium.GeoJson(
        geo.geojson,
        name="geojson",
    ).add_to(map)

    if info.geometry.geom_type != "Point":
        # For a point we want to give some space around it, but polygons should be
        # an exact fit
        map.fit_bounds(map.get_bounds())

    Fullscreen().add_to(map)

    satmap = folium.Map(
        location=[info.geometry.centroid[1], info.geometry.centroid[0]],
        zoom_start=17,
        scrollWheelZoom=False,
        tiles=SATELLITE_TILES,
        attr="Mapbox",
    )

    folium.GeoJson(
        geo.geojson,
        name="geojson",
    ).add_to(satmap)

    if True:
        # For a point we want to give some space around it, but polygons should be
        # an exact fit, and we also want to show the outline of the polygon on the
        # satellite image
        satmap.fit_bounds(map.get_bounds())
        def style_function(feature):
            return {
                "fillOpacity": 0,
                "weight": 4,
            }
        folium.GeoJson(
            info.geometry.geojson,
            name="geojson",
            style_function=style_function,
        ).add_to(satmap)
    Fullscreen().add_to(satmap)

    context = {
        "info": info,
        "map": map._repr_html_(),
        "satmap": satmap._repr_html_(),
        "center": info.geometry.centroid,
    }
    return render(request, "space.html", context)

def maps(request):
    site = get_site(request)
    types = Document.DOC_TYPES
    parents = []
    hits = {}
    type_list = {}
    getcolors = {}
    relevant_types = ["STEPPING_STONES", "CONNECTORS", "TRANSPORT", "POTENTIAL", "CONTEXT"]

    for each in types:
        if each[0] in relevant_types:
            parents.append(each[0])
            hits[each[0]] = []
            type_list[each[0]] = each[1]

    documents = Document.objects.filter(site=site, is_active=True, doc_type__in=relevant_types, is_shapefile=True).order_by("doc_type")
    for each in documents:
        t = each.doc_type
        hits[t].append(each)
        getcolors[each.id] = each.color

    for each in parents:
        if not hits[each]:
            parents.remove(each)

    context = {
        "maps": documents,
        "load_map": True,
        "parents": parents,
        "hits": hits,
        "boundaries": ReferenceSpace.objects.get(pk=983170),
        "type_list": type_list,
        "getcolors": getcolors,
        "title": "Maps",
        "icons": {
            1: "leaf",
            2: "draw-square",
            3: "train",
            4: "map-marker",
            5: "info-circle",
        },
        "corridor_mask": get_corridor_mask(site),
    }
    return render(request, "maps.html", context)

def report(request, show_map=False, lat=False, lng=False, site_selection=False):

    if show_map and not "lat" in request.GET:
        map = folium.Map(
            location=[-34.070078, 18.571595],
            zoom_start=10,
            scrollWheelZoom=True,
            attr="Mapbox",
        )
        context = {
            "load_map": True,
            "site_selection": site_selection,
            "lat": -34.07,
            "lng": 18.57,
        }
        return render(request, "website/report.map.html", context)
    elif not "lat" in request.GET and not lat:
        context = {
            "site_selection": site_selection,
        }
        return render(request, "website/report.start.html", context)

    info = get_object_or_404(ReferenceSpace, pk=988911)
    schools = get_object_or_404(Document, pk=983409)
    cemeteries = get_object_or_404(Document, pk=983426)
    parks = get_object_or_404(Document, pk=983479)
    rivers = get_object_or_404(Document, pk=983382)
    
    railway = get_object_or_404(Document, pk=2)
    centers = get_object_or_404(Document, pk=983491)
    remnants = get_object_or_404(Document, pk=983097)
    gardens = get_object_or_404(Document, pk=1)
    vegetation = get_object_or_404(Document, pk=983172)
    boundaries = ReferenceSpace.objects.get(pk=983170)

    # These are the layers we open by default on the map
    open_these_layers = [schools.id, cemeteries.id, parks.id, rivers.id, railway.id, remnants.id, gardens.id, boundaries.id, centers.id]

    if "lat" in request.GET:
        lat = float(request.GET["lat"])
        lng = float(request.GET["lng"])
    else:
        lat = float(lat)
        lng = float(lng)

    if "next" in request.POST:
        response = redirect("rehabilitation_assessment")
        response.set_cookie("lat", lat)
        response.set_cookie("lng", lng)
        return response

    center = geos.Point(x=lng, y=lat, srid=4326)
    center.transform(3857) # Transform Projection to Web Mercator     
    radius = 1000 # Number of meters distance
    circle = center.buffer(radius) 
    circle.transform(4326) # Transform back to WGS84 to create geojson

    try:
        point = geos.Point(x=lng, y=lat)
        veg = vegetation.spaces.get(geometry__intersects=point)
        veg = veg.get_vegetation_type()
    except:
        veg = None

    #parks = parks.spaces.filter(geometry__within=circle)
    #remnants = remnants.spaces.filter(geometry__distance_lte=(center, D(km=3)))

    parks = parks.spaces.filter(Q(geometry__within=circle)|Q(geometry__intersects=circle))
    cemeteries = cemeteries.spaces.filter(Q(geometry__within=circle)|Q(geometry__intersects=circle))
    schools = schools.spaces.filter(Q(geometry__within=circle)|Q(geometry__intersects=circle))
    remnants = remnants.spaces.filter(Q(geometry__within=circle)|Q(geometry__intersects=circle))
    gardens = gardens.spaces.filter(Q(geometry__within=circle)|Q(geometry__intersects=circle))
    rivers = rivers.spaces.filter(Q(geometry__within=circle)|Q(geometry__intersects=circle))
    railway = railway.spaces.filter(Q(geometry__within=circle)|Q(geometry__intersects=circle))
    centers = centers.spaces.filter(Q(geometry__within=circle)|Q(geometry__intersects=circle))

    # We want to figure out what the total river and railway length (in m) in the circle is.
    # To do so we need to convert to a coordinate system that measures things in m
    # See: https://gis.stackexchange.com/questions/180776/get-linestring-length-in-meters-python-geodjango
    length = 0
    for each in rivers:
        geom = each.geometry
        geom = geom.intersection(circle)
        geom.transform(3857)
        length += geom.length

    railway_length = 0
    for each in railway:
        geom = each.geometry
        geom = geom.intersection(circle)
        geom.transform(3857)
        railway_length += geom.length

    expansion = {}
    expansion["count"] = schools.count() + cemeteries.count() + parks.count() + centers.count()
    if expansion["count"] <= 1:
        expansion["rating"] = 0
        expansion["label"] = "<span class='badge bg-danger'>poor</span>"
    elif expansion["count"] <= 3:
        expansion["rating"] = 1
        expansion["label"] = "<span class='badge bg-warning'>okay</span>"
    else:
        expansion["rating"] = 2
        expansion["label"] = "<span class='badge bg-success'>great</span>"
    expansion["label"] = mark_safe(expansion["label"])

    connectors = {}
    connectors["count"] = length + railway_length
    if connectors["count"] <= 200:
        connectors["rating"] = 0
        connectors["label"] = "<span class='badge bg-danger'>poor</span>"
    elif connectors["count"] <= 500:
        connectors["rating"] = 1
        connectors["label"] = "<span class='badge bg-warning'>okay</span>"
    else:
        connectors["rating"] = 2
        connectors["label"] = "<span class='badge bg-success'>great</span>"
    connectors["label"] = mark_safe(connectors["label"])

    existing = {}
    existing["count"] = remnants.count() + gardens.count()
    if existing["count"] <= 0:
        existing["rating"] = 0
        existing["label"] = "<span class='badge bg-danger'>poor</span>"
    elif existing["count"] <= 2:
        existing["rating"] = 1
        existing["label"] = "<span class='badge bg-warning'>okay</span>"
    else:
        existing["rating"] = 2
        existing["label"] = "<span class='badge bg-success'>great</span>"
    existing["label"] = mark_safe(existing["label"])

    types = Document.DOC_TYPES
    parents = []
    hits = {}
    type_list = {}
    getcolors = {}
    relevant_types = [1,2,3,4,5]
    for each in types:
        e = int(each)
        if e in relevant_types:
            parents.append(e)
            hits[e] = []
            type_list[e] = each.label

    documents = Document.objects.filter(is_active=True, include_in_site_analysis=True).order_by("type")
    for each in documents:
        t = each.type
        hits[t].append(each)
        getcolors[each.id] = each.color

    for each in parents:
        if not hits[each]:
            parents.remove(each)

    context = {
        "parks": parks,
        "cemeteries": cemeteries,
        "rivers": rivers,
        "railway": railway,
        "centers": centers,
        "remnants": remnants,
        "gardens": gardens,
        "schools": schools,
        "expansion": expansion,
        "connectors": connectors,
        "existing": existing,
        "veg": veg,
        "center": center,
        "lat": lat,
        "lng": lng,
        "site_selection": site_selection,
        "open_these_layers": open_these_layers,
        "river_length": length,
        "railway_length": railway_length,
        "maps": documents,
        "load_map": True,
        "parents": parents,
        "hits": hits,
        "boundaries": boundaries,
        "type_list": type_list,
        "getcolors": getcolors,
        "title": "Maps",
        "icons": {
            1: "leaf",
            2: "draw-square",
            3: "train",
            4: "map-marker",
            5: "info-circle",
        },
        "properties": {"map_layer_style": "light-v10"},
    }
    return render(request, "website/report.html", context)

def geojson(request, id):
    info = Document.objects.get(pk=id)
    features = []
    spaces = info.spaces.all()
    intersection = False

    if "space" in request.GET:
        spaces = spaces.filter(id=request.GET["space"])

    if "lat" in request.GET and "lng" in request.GET:
        lat = float(request.GET.get("lat"))
        lng = float(request.GET.get("lng"))
        center = geos.Point(x=lng, y=lat, srid=4326)
        center.transform(3857) # Transform Projection to Web Mercator     
        radius = 1000 # Number of meters distance
        circle = center.buffer(radius) 
        circle.transform(4326) # Transform back to WGS84 to create geojson
        intersection = True
        spaces = spaces.filter(Q(geometry__within=circle)|Q(geometry__intersects=circle))

    geom_type = None
    for each in spaces:
        if each.geometry:
            geom = each.geometry
            if intersection:
                geom = each.geometry.intersection(circle)
            url = each.get_absolute_url()
            content = ""
            if each.photo:
                content = f"<a class='d-block' href='{url}'><img alt='{each.name}' src='{each.photo.image.thumbnail.url}' /></a><hr>"
            content = content + f"<a href='{url}'>View details</a>"
            content = content + f"<br><a href='/maps/{info.id}'>View source layer: <strong>{info}</strong></a>"
            if not geom_type:
                geom_type = geom.geom_type
            features.append({
                "type": "Feature",
                "geometry": json.loads(geom.json),
                "properties": {
                    "name": each.name,
                    "content": content,
                    "id": each.id,
                },
            })

    data = {
        "type":"FeatureCollection",
        "features": features,
        "geom_type": geom_type,
    }
    return JsonResponse(data)

def species_overview(request, vegetation_type=None):

    site = get_site(request)

    if "classification" in request.GET:
        classification = SpeciesFeatures.objects.get(pk=request.GET["classification"])
    else:
        classification = site.features.get(species_type=SpeciesFeatures.SpeciesType.CLASSIFICATION)

    samples = Species.objects.values_list("id", flat=True).filter(site=site, photo__isnull=False, features=classification)
    genus = Genus.objects.filter(species__site=site, species__features=classification)
    families = Family.objects.filter(species__site=site, species__features=classification)
    species = Species.objects.filter(site=site, features=classification)

    genus = genus.annotate(total=Count("species"))
    families = families.annotate(total=Count("species"))
    features = SpeciesFeatures.objects.all()
    features = SpeciesFeatures.objects.filter(site=site).order_by("species_type", "name").annotate(
        total=Count("species", filter=Q(species__site=site, species__features=classification))
    )

    features = features.filter(total__gt=0)
    try:
        samples = Species.objects.filter(pk__in=random.sample(list(samples), 3))
    except:
        samples = None

    context = {
        "genus": genus,
        "family": families,
        "load_datatables": True,
        "samples": samples,
        "all": species.count(),
        "features": features.exclude(species_type__in=[SpeciesFeatures.SpeciesType.TYPE, SpeciesFeatures.SpeciesType.CLASSIFICATION]),
        "plant_types": features.filter(species_type=SpeciesFeatures.SpeciesType.TYPE),
        "vegetation_type": vegetation_type,
        "menu": "species",
        "show_total_box": Species.objects.filter(site=site, features=classification).count(),
        "page": "all_species",

        # Because we have tabs above the <main>, we need to unround the top-left corner if the first tab is active
        "main_classes": "rounded-tl-none" if not "classification" in request.GET else None,
        "classification": classification,
    }
    return render(request, "species/overview.html", context)

def species_search(request, vegetation_type=None):

    site = get_site(request)
    samples = Species.objects.values_list("id", flat=True).filter(site=site, photo__isnull=False)
    genus = Genus.objects.filter(species__site=site)
    families = Family.objects.filter(species__site=site)
    species = Species.objects.filter(site=site)
    veg_types = VegetationType.objects.filter(site=site).annotate(
        total=Count("species", filter=Q(species__site=site))
    ).filter(total__gt=0)
    features = SpeciesFeatures.objects.filter(site=site).exclude(species_type=SpeciesFeatures.SpeciesType.CLASSIFICATION)
    spatial_classification = SpeciesFeatures.objects.filter(site=site, species_type=SpeciesFeatures.SpeciesType.CLASSIFICATION).exclude(name="Invasive")

    if vegetation_type:
        vegetation_type = VegetationType.objects.get(slug=vegetation_type)
        species = species.filter(vegetation_types=vegetation_type)
        samples = samples.filter(vegetation_types=vegetation_type)

        genus = genus.annotate(total=Count("species", filter=Q(species__vegetation_types=vegetation_type))).filter(total__gt=0)
        families = families.annotate(total=Count("species", filter=Q(species__vegetation_types=vegetation_type))).filter(total__gt=0)
        features = features.objects.filter(species__vegetation_types=vegetation_type).distinct()
    else:
        genus = genus.annotate(total=Count("species"))
        families = families.annotate(total=Count("species"))

    try:
        samples = Species.objects.filter(pk__in=random.sample(list(samples), 3))
    except:
        samples = None

    context = {
        "genus": genus,
        "family": families,
        "load_datatables": True,
        "samples": samples,
        "features": features,
        "vegetation_types": veg_types,
        "vegetation_type": vegetation_type,
        "veg_link": f"?vegetation_type={vegetation_type.id}" if vegetation_type else "",
        "menu": "species",
        "page": "search",
        "get_features": request.GET.getlist("feature"),
        "get_sources": request.GET.getlist("source"),
        "get_nurseries": request.GET.getlist("nursery"),
        "load_select2": True,
        "spatial_classification": spatial_classification,
        "nurseries": Page.objects.filter(site=site, page_type=Page.PageType.NURSERY),
        "main_classes": "hidden",

        # Sources is confusing to the regular user so let's now show that, only if they are editing a sources-related search result
        "sources": Document.objects.filter(site=site, doc_type="SPECIES_LIST") if request.GET.getlist("source") else None,
    }
    return render(request, "species/search.html", context)

def species_list(request, genus=None, family=None, vegetation_type=None, garden=None, garden_status=None):

    site = get_site(request)
    menu = "species"
    page = request.GET.get("page")
    title = _("Search results")
    nurseries = None

    species = Species.objects.filter(site=site)
    total_species = species.count()

    species = species \
        .prefetch_related("features").all()

    view = request.GET.get("view")
    if view == "photos":
        species = species.select_related("photo")
    elif view == "photos-extended" or view == "photos-data":
        species = species.prefetch_related("photos").all()
    if view == "table-extended":
        species = species.prefetch_related("vegetation_types").all()
        species = species.prefetch_related("colors").all()
    if garden_status == "BULK_ADD":
        view = "table-bulk-add"

    if genus:
        genus = get_object_or_404(Genus, pk=genus)
        species = species.filter(genus=genus)
        full_list = Genus.objects.all()
    if family:
        family = get_object_or_404(Family, pk=family)
        species = species.filter(family=family)
        full_list = Family.objects.all()

    if "vegetation_type" in request.GET:
        vegetation_type = VegetationType.objects.get(pk=request.GET["vegetation_type"])
        species = species.filter(vegetation_types=vegetation_type)
    elif vegetation_type:
        vegetation_type = VegetationType.objects.get(slug=vegetation_type)
        species = species.filter(vegetation_types=vegetation_type)
    elif "spatial_classification" in request.GET:
        vegetation_type = SpeciesFeatures.objects.get(pk=request.GET["spatial_classification"])
        species = species.filter(features=vegetation_type)

    if garden is not None:
        # This is for when we open the list of species for a particular garden
        if not (garden := get_garden(request, garden)):
            return redirect("planner")
        species = species.filter(garden_plants__garden=garden, garden_plants__status=garden_status)
        if garden_status == "BULK_ADD":
            title = _("Plant list - bulk add")
        else:
            title = _("My plants: ")
            title += _("current plants") if garden_status == "PRESENT" else _("future plants")
        menu = "planner"
        page = garden_status
    elif "garden_id" in request.COOKIES:
        # In case the user isn't opening a garden-specific page but they do have a garden
        # that they are managing; in which case we want to show the right buttons to save species
        garden = get_garden(request, request.COOKIES.get("garden_id"))

    in_garden_future = None
    in_garden_present = None
    if garden:
        in_garden_future = Species.objects.filter(garden_plants__garden=garden, garden_plants__status="FUTURE")
        in_garden_present = Species.objects.filter(garden_plants__garden=garden, garden_plants__status="PRESENT")

    features = None
    if "feature" in request.GET:
        features = SpeciesFeatures.objects.filter(pk__in=request.GET.getlist("feature"))
        if request.GET.get("search") == "all":
            for each in features:
                species = species.filter(features=each)
        else:
            species = species.filter(features__in=features)

    source = None
    if "source" in request.GET:
        source = Document.objects.get(pk=request.GET["source"])
        species = species.filter(log__file__attached_to=source, site=site)

    if "nursery" in request.GET:
        nurseries = Page.objects.filter(page_type=Page.PageType.NURSERY, pk__in=request.GET.getlist("nursery"), is_active=True, site=site)
        species = species.filter(inventory__nursery__in=nurseries)
        if "in_stock" in request.GET:
            species = species.filter(inventory__in_stock=True)
        title = _("Nursery inventory:") + " " + ", ".join(nurseries.values_list("name", flat=True))
        
    colors = None
    if "color" in request.GET:
        colors = Color.objects.filter(pk__in=request.GET.getlist("color"))
        species = species.filter(colors__in=colors)

    species = species.distinct()

    info = None
    photo = None

    if "page" in request.GET:
        try:
            info = Page.objects.get(site=site, slug=request.GET["page"])
            photos = info.photos.all()
            if photos:
                photo = info.photos.all()[0]
        except:
            info = None

    if view == "table-bulk-add":
        # Forget about all the species filtering and instead 
        # show ALL the species so users can add them
        species = Species.objects.filter(site=site)

    context = {
        "species_list": species,
        "load_datatables": True,
        "features": features,
        "vegetation_type": vegetation_type,
        "menu": menu,
        "page": page,
        "info": info,
        "photo": photo,
        "garden": garden,
        "in_garden_present": in_garden_present,
        "in_garden_future": in_garden_future,
        "title": title,
        "hide_species_tabs": True,
        "total_species": total_species,
        "planner_tab": "my_plants" if garden_status else None,
        "nurseries": nurseries,
        "source": source,
        "colors": colors,
        "view": view,

        # Because we have tabs above the <main>, we need to unround the top-left corner if the first tab is active
        "main_classes": "rounded-tl-none" if view == "photos-data" or not view else None,
        "show_bulk_add": True if garden_status else False,
    }

    if view == "table-bulk-add":
        if request.GET.get("language"):
            # The language GET param includes the id of the language + single/all to indicate how many 
            # common names to show (e.g. 6_all). We need to split to get the language ID
            language = Language.objects.get(pk=request.GET.get("language").split("_", 1)[0])
        else:
            language = site.language

        context.update({
            "languages": Language.objects.filter(site_species=site) if garden_status else None,
            "language": language,
            "names": "all" if "_all" in request.GET.get("language","") else "single",
        })

    return render(request, "species/list.html", context)

def species_search_inaturalist(request, garden):

    if not (garden := get_garden(request, garden)):
        return redirect("planner")

    if "selected" in request.GET:
        species_name = request.GET["selected"]
        species = Species.objects.filter(name=species_name)
        if not species:
            species = Species.objects.create(name=species_name)
            species.get_taxa_info()
        else:
            species = species.first()
        try:
            GardenSpecies.objects.create(species=species, garden=garden, status="PRESENT")
        except Exception as e:
            messages.error(
                request,
                format_html(
                    '{}<hr class="mt-3 mb-3">This is the technical error from the system: <br><strong>{}</strong>',
                    _("We could not add this property. It likely already exists in your portfolio. "
                      "Please review and try again if needed."),
                    str(e),
                ),
            )
        return redirect(request.path + f"?added={species.id}")

    context = {
        "load_select2": True,
        "species": Species.objects.get(pk=request.GET["added"]) if "added" in request.GET else None,
        "menu": "planner",
        "page": "plants",
        "garden": garden,
    }
    return render(request, "species/search.inaturalist.html", context)

def rehabilitation_assessment(request, title="Assess and imagine"):
    if "next" in request.POST:
        if title == "Assess and imagine":
            return redirect("rehabilitation_plant_selection")
        elif title == "Design your garden":
            return redirect("rehabilitation_workplan")
        elif title == "Make a work plan":
            return redirect("rehabilitation_monitoring")
    context = {
        "title": title,
        "social": Page.objects.get(slug="social-assessment"),
        "ecological": Page.objects.get(slug="ecological-assessment"),
        "vision": Page.objects.get(slug="vision-and-mission"),
    }
    return render(request, "website/assessment.html", context)

def rehabilitation_design(request):
    context = {
        "info": Page.objects.get(slug="design-your-garden"),
    }
    return render(request, "website/design.html", context)

def rehabilitation_workplan(request):
    context = {
        "info": Page.objects.get(slug="workplan"),
    }
    return render(request, "website/workplan.html", context)

def rehabilitation_monitoring(request):
    context = {
        "info": Page.objects.get(slug="monitoring"),
    }
    return render(request, "website/monitoring.html", context)

def rehabilitation_plant_selection(request):
    context = {
    }
    return render(request, "website/assessment.html", context)

# Get species text in the local language, with English as a fall-back
def fetch_species_text(request, species):
    info = SpeciesText.objects.filter(language__code=request.language, species=species)
    if not info:
        info = SpeciesText.objects.filter(language_id=1, species=species)
    if info:
        return info[0]
    else:
        return SpeciesText()

@csrf_exempt
def species(request, id):
    site = get_site(request)
    info = get_object_or_404(Species, pk=id)
    details = fetch_species_text(request, info)

    garden = None
    in_garden = None
    if "garden_id" in request.COOKIES:
        garden = get_garden(request, request.COOKIES.get("garden_id"))
        in_garden = GardenSpecies.objects.filter(garden=garden, species=info).first()

    if request.method == "POST":
        response = {
            "success": True,
        }
        classes = request.POST.get("classes")
        if "btn-green" in classes or "btn-gray" in classes:
            # User wants to remove a species
            GardenSpecies.objects.filter(garden=garden, species=info).delete()
            response["action"] = "removed"
        elif "btn-white" in classes or "btn-light" in classes:
            if in_garden:
                in_garden.status = request.POST["action"]
                in_garden.save()
                response["action"] = "changed"
            else:
                GardenSpecies.objects.create(garden=garden, species=info, status=request.POST["action"])
                response["action"] = "created"
        return JsonResponse(response)

    photo = None
    photos = Photo.objects.filter(species=info)
    # TODO: CHECK ON position
    #position__gte=1)

    if photos:
        if "photo" in request.GET:
            photo = photos.get(pk=request.GET["photo"])
        else:
            photo = photos[0]

    context = {
        "info": info,
        "details": details,
        "photos": photos,
        "title": info.name,
        "menu": "species",
        "garden": garden,
        "in_garden": in_garden,
        "photo": photo,
        "nursery_stock": NurseryInventory.objects.filter(species=info, nursery__site=site).order_by("nursery", "price"),
        "main_classes": "relative",
        "is_corridor_species": True if site in info.site.all() else False,
    }

    return render(request, "species/profile.html", context)

def species_data(request, id):
    site = get_site(request)
    info = get_object_or_404(Species, pk=id)
    sources = SpeciesVegetationTypeLink.objects.filter(species=info, vegetation_type__site=site)
    photos = Photo.objects.filter(species=info)
    details = fetch_species_text(request, info)

    context = {
        "info": info,
        "details": details,
        "photos": photos,
        "title": info.name,
        "menu": "species",
        "sources": sources,
        "main_classes": "relative",
    }

    return render(request, "species/data.html", context)

def species_sources(request):
    site = get_site(request)
    
    context = {
        "menu": "resources",
        "documents": Document.objects.filter(site=site, doc_type="SPECIES_LIST", is_active=True),
        "title": _("Species source document"),
        "page": "sources",
    }
    return render(request, "species/sources.html", context)

def species_source(request, id):
    site = get_site(request)
    info = Document.objects.get(site=site, doc_type="SPECIES_LIST", pk=id)
    species = Species.objects.filter(log__file__attached_to=info, site=site).prefetch_related("features").all()

    view = request.GET.get("view")
    if view == "photos":
        species = species.select_related("photo")
    elif view == "photos-extended" or view == "photos-data":
        species = species.prefetch_related("photos").all()
    if view == "table-extended":
        species = species.prefetch_related("vegetation_types").all()
        species = species.prefetch_related("colors").all()

    context = {
        "menu": "species",
        "info": info,
        "species_list": species,
        "title": info.name,
        "body_padding": True,
    }

    return render(request, "species/source.html", context)

def gardens(request):
    site = get_site(request)
    gardens = Garden.objects.prefetch_related("organizations").filter(is_active=True, site=site)
    context = {
        "gardens": gardens,
        "page_info": get_object_or_404(Page, slug="gardens", site=site),
        "load_datatables": True,
        "page": "gardens",
        "menu": "gardens",
        "load_map": True,
        "corridor_mask": get_corridor_mask(site),
        "hide_progress_view_gardens": True,
    }
    return render(request, "gardens/index.html", context)

def gardens_map(request):
    site = get_site(request)
    gardens = Garden.objects.prefetch_related("organizations").filter(is_active=True, site=site)
    context = {
        "gardens": gardens,
        "info": Page.objects.get(pk=2),
        "page": "gardens_map",
        "load_map": True,
        "mapstyle": MapStyle.objects.get(pk=3),
        "corridor_mask": get_corridor_mask(site),
        "load_datatables": True,
        "menu": "gardens",
    }
    return render(request, "gardens/map.html", context)

def garden(request, id):
    info = Garden.objects_unfiltered.get(pk=id)
    site = get_site(request)
    show_garden = True if info.is_active else False

    if not info.is_active and request.user.is_authenticated:
        if info.user and info.user == request.user:
            show_garden = True
        elif request.user.is_staff:
            show_garden = True

    if not show_garden:
        raise Http404("This garden was not found.")
    elif not info.is_active:
        if info.progress.get("joined"):
            messages.warning(request, _("This garden is currently being reviewed and will be activated shortly. Thanks for being part of our corridor!"))
        else:
            messages.warning(request, _("This garden is not yet publicly available - this is a preview."))

    try:
        photos = Photo.objects.filter(garden=info).order_by("-date")[:12]
    except:
        photos = None

    context = {
        "info": info,
        "photos": photos,
        "title": info.name,
        "menu": "gardens",
        "body_padding": True,
        "load_map": True,
        "corridor_mask": get_corridor_mask(site),
        "plants": Species.objects.filter(garden_plants__garden=info, garden_plants__status="PRESENT"),
        "tab": "garden",

        # Because we have tabs above the <main>, we need to unround the top-left corner if the first tab is active
        "main_classes": "rounded-tl-none" if garden else None,
        "score_present": get_garden_score(info, "PRESENT"),
    }
    return render(request, "gardens/garden.html", context)

def garden_score_overview(request, id):

    info = Garden.objects_unfiltered.get(pk=id)
    site = get_site(request)
    show_garden = True if info.is_active else False

    if not info.is_active and request.user.is_authenticated:
        if info.user and info.user == request.user:
            show_garden = True
        elif request.user.is_staff:
            show_garden = True

    if not show_garden:
        raise Http404("This garden was not found.")
    elif not info.is_active:
        messages.warning(request, _("This garden is not yet publicly available - this is a preview."))

    context = {
        "menu": "about",
        "page": "gardens",
        "tab": "score",
        "title": _("Score"),
        "info": info,
        "score_present": get_garden_score(info, "PRESENT"),
        "score_future": get_garden_score(info, "FUTURE") if GardenSpecies.objects.filter(garden=info, status="FUTURE").exists() else None,
    }
    return render(request, "gardens/score.overview.html", context)


def garden_form(request, id=None, token=None, uuid=None):

    info = None
    new_garden = True
    if id:
        if not request.user.is_authenticated:
            messages.warning(request, "You must be logged in to access that page.")
            return redirect("index")
        new_garden = False
        ModelForm = modelform_factory(Garden, fields=["name", "description", "phase_assessment", "phase_alienremoval", "phase_landscaping", "phase_pioneers", "phase_birdsinsects", "phase_specialists", "phase_placemaking", "organizations"])
        info = Garden.objects_unfiltered.get(pk=id)
        form = ModelForm(request.POST or None, instance=info)
    elif uuid:
        manager = GardenManager.objects.filter(garden__uuid=uuid, token=token)
        if not manager.exists():
            messages.error(request, "The link is invalid. Please select a garden and re-request a link or contact us if in doubt.")
            return redirect("gardens")
        elif manager[0].token_expiration_date < timezone.now():
            messages.error(request, "The link has expired. Please re-request a link a new below contact us if in doubt.")
            return redirect("garden_manager", manager[0].garden.id)
        else:
            info = manager[0].garden
            new_garden = False
            ModelForm = modelform_factory(Garden, fields=["name", "description", "phase_assessment", "phase_alienremoval", "phase_landscaping", "phase_pioneers", "phase_birdsinsects", "phase_specialists", "phase_placemaking"])
            form = ModelForm(request.POST or None, instance=info)
    else:
        labels = {
            "name": "Garden name",
        }
        ModelForm = modelform_factory(Garden, fields=["name", "description", "phase_assessment", "phase_alienremoval", "phase_landscaping", "phase_pioneers", "phase_birdsinsects", "phase_specialists", "phase_placemaking"], labels=labels)
        form = ModelForm(request.POST or None)

    if request.method == "POST":
        if "photographer" in request.POST:
            Photo.objects.create(
                description = request.POST.get("description"),
                author = request.POST.get("photographer"),
                image = request.FILES.get("photo"),
                garden = info,
            )
            messages.success(request, "The new photo has been added.")
            return redirect(request.get_full_path())
        elif form.is_valid():
            info = form.save()
            if request.POST.get("lat") and request.POST.get("lng"):
                try:
                    lat = float(request.POST.get("lat"))
                    lng = float(request.POST.get("lng"))
                    info.geometry = geos.Point(lng, lat)
                except:
                    pass
                info.save()
            if new_garden:
                info.is_active = False
                info.source_id = 8
                info.original = request.POST
                info.save()

                mailcontext = {
                    "info": info,
                    "uploader": request.POST.get("your_name"),
                    "email": request.POST.get("email"),
                    "phone": request.POST.get("phone"),
                    "link": reverse("garden", args=[info.id]) + "?uuid=" + str(info.uuid),
                }
                msg_html = render_to_string("mailbody/newgarden.html", mailcontext)
                msg_plain = render_to_string("mailbody/newgarden.txt", mailcontext)

                sender = f'"{site.name}" <{site.email}>'
                recipient = sender

                send_mail(
                    "New garden added: " + info.name,
                    msg_plain,
                    sender,
                    [recipient],
                    html_message=msg_html,
                )

                messages.success(request, "Thanks! We have received your garden details. We will review this and get back to you (might take a week or so, please stay tuned).")
                return redirect("index")
            else:

                if uuid:
                    mailcontext = {
                        "info": info,
                        "manager": manager[0],
                    }
                    msg_html = render_to_string("mailbody/gardenupdate.html", mailcontext)
                    msg_plain = render_to_string("mailbody/gardenupdate.txt", mailcontext)

                    sender = f'"{site.name}" <{site.email}>'
                    recipient = sender

                    send_mail(
                        "Garden updated: " + info.name,
                        msg_plain,
                        sender,
                        [recipient],
                        html_message=msg_html,
                    )

                messages.success(request, "Information was saved.")
                return redirect(info.get_absolute_url())
        else:
            messages.error(request, "We could not save your form, please fill out all fields")
    context = {
        "info": info,
        "form": GardenForm(),
    }
    return render(request, "garden.form.html", context)

def garden_manager(request, id):
    info = Garden.objects.get(pk=id)
    if "email" in request.POST:
        email = request.POST.get("email").lower().strip()
        manager = info.managers.filter(email=email)
        if manager:
            manager = manager[0]
            token = secrets.token_urlsafe()
            manager.token = token
            manager.token_expiration_date = timezone.now() + relativedelta(days=30)
            manager.save()
            link = reverse("garden_form", args=[info.uuid, token])
            link = request.build_absolute_uri(link)

            mailcontext = {
                "name": manager.name,
                "garden": info.name,
                "link": link,
            }
            msg_html = render_to_string("mailbody/managegarden.html", mailcontext)
            msg_plain = render_to_string("mailbody/managegarden.txt", mailcontext)

            sender = '"Fynbos Corridor Collaboration Website" <info@fynboscorridors.org>'
            recipient = f"{manager.name} <{manager.email}>"

            send_mail(
                "Manage garden information: " + info.name,
                msg_plain,
                sender,
                [recipient],
                html_message=msg_html,
            )
            messages.success(request, f"We have send you an e-mail link to modify the garden information. Please check your Notifications or Spam folder if you don't see this.")
        else:
            messages.error(request, f"Your e-mail address was not found. Are you sure this was registered? If so, please <a href='contact'>contact us</a> and we will correct this.")

    context = {
        "no_index": True,
        "info": info,
    }
    return render(request, "website/garden.manager.html", context)

def vegetation_types(request):
                
    site = get_site(request)
    info = site.vegetation_types_map
    spaces = info.spaces.all()

    # We want to redirect to a particular vegetation type. The ID of the Space is passed in the
    # url so we have to figure out to which vegetation type this corresponds
    if "redirect" in request.GET:
        space = spaces.get(pk=request.GET["redirect"])
        vegetation_type = VegetationType.objects.get(spaces=space)
        return redirect(vegetation_type.get_absolute_url())

    features = []
    simplify_factor = None

    colors = ["green", "blue", "red", "orange", "brown", "navy", "teal", "purple", "pink", "maroon", "chocolate", "gold", "ivory", "snow"]
    color_features = {}

    count = 0
    legend = {}
    properties = None
    show_individual_colors = True

    for each in spaces:
        geom_type = each.geometry.geom_type
        geo = each.geometry
        url = each.get_absolute_url()

        # If we need separate colors we'll itinerate over them one by one
        if show_individual_colors:
            try:
                color = colors[count]
                count += 1
            except:
                color = colors[0]
                count = 0
            legend[color] = each.name

        content = ""
        content = content + f"<a href='?redirect={each.id}'>View details</a>"

        try:
            features.append({
                "type": "Feature",
                "geometry": json.loads(geo.json),
                "properties": {
                    "name": str(each),
                    "id": each.id,
                    "content": content,
                    "color": color if color else "",
                },
            })
        except Exception as e:
            messages.error(request, f"We had an issue reading one of the items which had an invalid geometry ({each}). Error: {str(e)}")

    data = {
        "type":"FeatureCollection",
        "features": features,
        "geom_type": geom_type,
    }

    context = {
        "all": VegetationType.objects.filter(site=site),
        "info": Page.objects.get(pk=1),
        "page": "vegetation_types",
        "menu": "maps",

        "load_map": True,
        "load_leaflet_item": True,
        "load_datatables": True,
        "data": data,
        "properties": properties,
        "show_individual_colors": show_individual_colors,
        "colors": colors,
        "features": features,
        "mapstyle": properties.mapstyle if properties else None,

    }
    return render(request, "fcc/vegetationtypes.html", context)

def vegetation_type(request, slug):

    info = get_object_or_404(VegetationType, slug=slug)

    if "download" in request.POST:
        geo = info.spaces.all()[0].geometry
        response = HttpResponse(geo.geojson, content_type="application/json")
        response["Content-Disposition"] = f"attachment; filename=\"{info.name}.geojson\""
        return response

    map = folium.Map(
        zoom_start=14,
        scrollWheelZoom=False,
        attr="Mapbox",
    )

    Fullscreen().add_to(map)

    for each in info.spaces.all():
        folium.GeoJson(
            each.geometry.geojson,
            name="geojson",
        ).add_to(map)

    map.fit_bounds(map.get_bounds())

    context = {
        "info": info,
        "map": map._repr_html_(),
        "menu": "maps",
        "page": "vegetation_types",
        "title": str(info),
        "photos": Photo.objects.filter(species__vegetation_types=info).order_by("?")[:1],
    }
    return render(request, "fcc/vegetationtype.html", context)

def profile(request, section=None, lat=None, lng=None, id=None, subsection=None):

    vegetation = get_object_or_404(Document, pk=983172)
    veg = None
    link = None

    if "next" in request.POST:
        return redirect("rehabilitation_design")

    if not lat:
        lat = request.COOKIES.get("lat")
        lng = request.COOKIES.get("lng")

    if lat and lng:
        link = f"/profile/{lat},{lng}/"

    try:
        lat = float(lat)
        lng = float(lng)
        center = geos.Point(lng, lat)
        veg = vegetation.spaces.get(geometry__intersects=center)
        veg = VegetationType.objects.get(spaces=veg)
        suburb = ReferenceSpace.objects.filter(source_id=334434, geometry__intersects=center)
        species = Species.objects.filter(vegetation_types=veg)
        if suburb:
            suburb = suburb[0].name.title()
    except:
        messages.warning(request, f"We are unable to locate the relevant vegetation type. Please make sure to <a href='/fynbos-rehabilitation/site-selection/'>select a site on the map</a> first, so that we can load the relevant plant species for your chosen location.")
        suburb = None
        species = None

    context = {
        "lat": lat,
        "lng": lng,
        "link": link,
        "info": veg,
        "section": section,
        "subsection": subsection,
        "suburb": suburb,
        "page": Page.objects.get(slug="plant-selection"),
        "species": species,
    }

    if section == "plants":

        if subsection == "pioneers":
            context["title"] = "Pioneer species"
            species = species.filter(features__id=125)
            context["species_list"] = species

        elif subsection == "birds":
            context["title"] = "Bird-friendly species"
            context["sugarbird_list"] = species.filter(features__id__in=[111,113,114])
            context["sunbird_list"] = species.filter(features__id=133)
            context["bird_list"] = species.filter(features__id=109)

        elif subsection == "insects":
            context["title"] = "Insect-friendly species"
            context["bee_list"] = species.filter(features__id=110)
            context["monkeybeetle_list"] = species.filter(features__id=112)

        elif subsection == "edible":
            context["title"] = "Edible plant species"
            species = species.filter(features__id=123)
            context["species_list"] = species

        elif subsection == "medicinal":
            context["title"] = "Medicinal plant species"
            species = species.filter(features__id=115)
            context["species_list"] = species

        context["photos_first"] = True

    elif section == "nearby":
        
        files = {
            "schools": 983409,
            "cemeteries": 983426,
            "parks": 983479,
            "rivers": 983382,
            "remnants": 983097,
        }

        capetown = get_object_or_404(ReferenceSpace, pk=988911)
        source_document = get_object_or_404(Document, pk=files[subsection])

        center = geos.Point(x=lng, y=lat, srid=4326)
        center.transform(3857) # Transform Projection to Web Mercator     
        radius = 1000 # Number of meters distance
        circle = center.buffer(radius) 
        circle.transform(4326) # Transform back to WGS84 to create geojson

        layer = source_document.spaces.filter(Q(geometry__within=circle)|Q(geometry__intersects=circle))

        if not layer:
            radius = 2000 # Number of meters distance
            circle = center.buffer(radius) 
            circle.transform(4326) # Transform back to WGS84 to create geojson

            messages.warning(request, "We could not find anything in the regular area search, so we expanded our search to cover a wider area.")
            layer = source_document.spaces.filter(Q(geometry__within=circle)|Q(geometry__intersects=circle))

        map = folium.Map(
            location=[lat,lng],
            zoom_start=14,
            scrollWheelZoom=False,
            attr="Mapbox",
        )

        folium.GeoJson(
            circle.geojson,
            name="geojson",
        ).add_to(map)

        Fullscreen().add_to(map)

        satmap = folium.Map(
            location=[lat,lng],
            zoom_start=17,
            scrollWheelZoom=False,
            tiles=SATELLITE_TILES,
            attr="Mapbox",
        )

        def style_function(feature):
            return {
                "fillOpacity": 0,
                "weight": 4,
                "color": "#fff",
            }

        folium.GeoJson(
            circle.geojson,
            name="geojson",
            style_function=style_function,
        ).add_to(satmap)

        satmap.fit_bounds(map.get_bounds())
        Fullscreen().add_to(satmap)

        folium.GeoJson(
            capetown.geometry.geojson,
            name="geojson",
            style_function=style_function,
        ).add_to(satmap)

        for each in layer:
            geom = each.geometry.intersection(circle)

            folium.GeoJson(
                geom.geojson,
                name="geojson",
            ).add_to(map)

            folium.GeoJson(
                geom.geojson,
                name="geojson",
            ).add_to(satmap)

        context["map"] = map._repr_html_()
        context["satmap"] = satmap._repr_html_()
        context["layer"] = layer
        context["source"] = source_document

    return render(request, "website/profile.html", context)

def photos(request, garden=None, photo=None):
    photos = Photo.objects.filter(garden__isnull=False)
    if garden:
        photos = photos.filter(garden_id=garden)
        garden = Garden.objects.get(pk=garden)
    paginator = Paginator(photos, 60)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    if photo:
        photo = photos.get(pk=photo)

    context = {
        "photos": page_obj,
        "photo": photo,
        "garden": garden,
    }
    return render(request, "website/photos.html", context)

def corridors_rivers_methodology(request):

    rivers = ReferenceSpace.objects.filter(source_id=983382, meta_data__poor_quality_river=True)
    river_segments = Document.objects.get(pk=5)
    river_buffer = Document.objects.get(pk=3)
    bionet_flat = Document.objects.get(pk=4)
    bionet_buffer = Document.objects.get(pk=6)

    context = {
        "rivers": rivers,
        "river_segments": river_segments.spaces.all()[0].geometry,
        "river_buffer": river_buffer.spaces.all()[0].geometry,
        "bionet_flat": bionet_flat.spaces.all()[0].geometry,
        "bionet_buffer": bionet_buffer.spaces.all()[0].geometry,
        "load_map": True,
        "lat": -33.9790,
        "lng": 18.5284,
        "corridors": Corridor.objects.all(),
        "page": "methodology",
        # Run this if the rivers should show, e.g. for screenshotting
        #"final_rivers": [989882, 990004, 990036, 989903, 990127, 989920, 989924, 990032, 990020],
    }
    return render(request, "website/corridors.rivers.methodology.html", context)

def update_map(request):

    rivers = ReferenceSpace.objects.filter(source_id=983382, meta_data__poor_quality_river=True)

    # ONCE OFF DOCUMENT CREATION

    river_segments = Document.objects.filter(name="Rivers with poor quality and not close to Bionet")
    if river_segments:
        river_segments = river_segments[0]
    else:
        river_segments = Document.objects.create(
            name = "Rivers with poor quality and not close to Bionet",
            content = "This document contains the rivers (with buffer) that are NOT close to bionet. It is used for our priority map. It can be auto-generated through code that is run in the priority_map() function in views.py. Do not edit this map manually.",
        )

    river_buffer = Document.objects.filter(name="Poor quality rivers with buffer")
    if river_buffer:
        river_buffer = river_buffer[0]
    else:
        river_buffer = Document.objects.create(
            name = "Poor quality rivers with buffer",
            content = "This document is generated by taking low-quality rivers and giving them a certain buffer. It is used for our priority map. It can be auto-generated through code that is run in the priority_map() function in views.py. Do not edit this map manually.",
        )

    bionet_flat = Document.objects.filter(name="Bionet - flat file")
    if bionet_flat:
        bionet_flat = bionet_flat[0]
    else:
        bionet_flat = Document.objects.create(
            name = "Bionet - flat file",
            content = "This document contains all of bionet, but all elements are grouped together. It is used for our priority map. It can be auto-generated through code that is run in the priority_map() function in views.py. Do not edit this map manually.",
        )

    bionet_buffer = Document.objects.filter(name="Bionet - with buffer")
    if bionet_buffer:
        bionet_buffer = bionet_buffer[0]
    else:
        bionet_buffer = Document.objects.create(
            name = "Bionet - with buffer",
            content = "This document contains all of bionet, but all elements are grouped together and given a buffer. It is used for our priority map. It can be auto-generated through code that is run in the priority_map() function in views.py. Do not edit this map manually.",
        )

    # MARK ALL THE RIVERS
    if "new_rivers" in request.GET:
        rivers = get_object_or_404(Document, pk=983382)
        badrivers = [
            "DIEP RIVER",
            "DIEPRIVIER",
            "EERSTE RIVER",
            "EERSTERIVIER",
            "ELSIESKRAAL",
            "ELSIESKRAAL CANAL",
            "extension of channel into Salt",
            "extension of Liesbeek into Salt",
            "KUILS RIVER",
            "KUILSRIVIER CHANNEL",
            "MOSSELBANK RIVER",
            "MOSSELBANKRIVIER",
            "SALT RIVER",
            "SAND RIVER",
            "SANDRIVIER",
            "SIR LOWRY'S PASS RIVER",
            "stream extension to Eerste River",
            "ZEEKOEVLEI",
            "ZEEKOEVLEI CANAL",
            "BIG LOTUS RIVER CANAL", # Manually added
            "BIG LOTUS RIVER/NYANGA CANAL", # Manually added
        ]
        a = []
        for each in rivers.spaces.all():
            if each.name in badrivers:
                each.meta_data = {"poor_quality_river": True}
                each.save()
        messages.success(request, f"New rivers are indexed! poor_quality_river=True in meta_data")

    if "update" in request.GET:
        from django.contrib.gis.db.models import Union
        from django.contrib.gis.db.models.functions import MakeValid

        combined = rivers.aggregate(union=Union("geometry"))
        geo = combined["union"]

        # Adding a buffer as per: https://gis.stackexchange.com/questions/228988/add-buffer-around-polygon-in-meters-using-geodjango
        distance = 400 # distance in meter
        buffer_width = distance / 40000000.0 * 360.0
        geo = geo.buffer(buffer_width)

        ReferenceSpace.objects.create(
            name = "Rivers with buffer",
            content = f"Automatically created from the original shapefile, by adding a {distance}m buffer.",
            source = river_buffer,
            geometry = geo,
        )
        messages.success(request, f"We created RIVERS WITH BUFFERS with {distance}m distance")

        bionet = Document.objects.get(pk=983134)

        spaces = bionet_flat.spaces.all()
        spaces.delete()

        # We had invalid geometry in the Bionet shapefile. It is now fixed, but if we 
        # have new geometry that is again invalid, then run this again:
        #bionet.spaces.all().update(geometry=MakeValid("geometry"))

        combined = bionet.spaces.all().aggregate(union=Union("geometry"))
        geo = combined["union"]

        ReferenceSpace.objects.create(
            name = "Bionet in a single layer",
            content = f"Automatically created from the original shapefile, unified into a single layer.",
            source = bionet_flat,
            geometry = geo,
        )
        messages.success(request, f"We created bionet as a single layer")

        space = bionet_flat.spaces.all()[0]
        geo = space.geometry
        distance = 400 # distance in meter
        buffer_width = distance / 40000000.0 * 360.0
        geo = geo.buffer(buffer_width)

        ReferenceSpace.objects.create(
            name = "Bionet with a buffer",
            content = f"Automatically created from the original shapefile, with a buffer of {buffer_width}m.",
            source = bionet_buffer,
            geometry = geo,
        )
        messages.success(request, f"We created BIONET WITH BUFFERS with {distance}m distance")

    #### END OF UPDATING CODE ####

    if "calculate_difference" in request.GET:
        geo_bionet = bionet_buffer.spaces.all()[0].geometry        
        geo_rivers = river_buffer.spaces.all()[0].geometry        

        spaces = river_segments.spaces.all()
        spaces.delete()

        geo = geo_rivers.difference(geo_bionet)
        ReferenceSpace.objects.create(
            name = "Rivers far from Bionet",
            content = f"Automatically created from the original shapefile.",
            source = river_segments,
            geometry = geo,
        )

    ### END OF SECOND UPDATING PART OF CODE

    return render(request, "website/map.update.html")

def page(request, slug, menu=None):

    site = get_site(request)

    if request.user.is_authenticated:
        info = get_object_or_404(Page, slug=slug, site=site)
        if not info.is_active:
            messages.warning(request, "This page is not currently published and not publicly available.")
    else:
        info = get_object_or_404(Page, slug=slug, is_active=True, site=site)

    # We can use GARDEN in uppercase in the next_link and it will automatically be swapped for the garden id
    # E.g. used in the requirements page
    if info.meta_data and "next_link" in info.meta_data and "GARDEN" in info.meta_data["next_link"]:
        garden = get_garden(request, request.COOKIES.get("garden_id"), silent_fail=True)
        info.meta_data["next_link"] = info.meta_data["next_link"].replace("GARDEN", str(garden.id))

    context = {
        "info": info,
        "title": info.name,
        "menu": menu,
        "slug": slug,
        "design": "multicol" if "multicol" in request.GET else None,
        "body_padding": True,
    }
    return render(request, "page.html", context)

def page_join(request, slug, menu=None):

    site = get_site(request)
    info = get_object_or_404(Page, slug=slug, is_active=True, site=site)

    if request.method == "POST":
        email = request.POST.get("email")
        name = request.POST.get("name")
        organization = request.POST.get("organization")
        message = request.POST.get("message")

        mailcontext = {
            "email": email,
            "name": name,
            "organization": organization,
            "message": message,
            "page": info,
        }
        sender = f'"{site.name}" <{site.email}>'

        msg_html = render_to_string("mailbody/message.html", mailcontext)
        msg_plain = render_to_string("mailbody/message.txt", mailcontext)

        send_mail(
            f"Message from {name} - {site}",
            msg_plain,
            sender,
            [sender],
            fail_silently=False,
            html_message=msg_html,
        )
        messages.success(request, _("Thanks, we have received your message! We will try to get back to you as soon as possible."))

    context = {
        "info": info,
        "title": info.name,
        "menu": menu,
        "slug": slug,
        "design": "multicol" if "multicol" in request.GET else None,
        "photo": Photo.objects.filter(species__site=site, position=1).order_by("?").first(),
        "body_padding": True,
    }
    return render(request, "join.html", context)

def corridors_rivers(request):
    context = {
        "info": Page.objects.get(slug="high-impact-strategic-river-corridors"),
        "corridors": Corridor.objects.all(),
    }
    return render(request, "website/corridors.rivers.html", context)

def corridor_rivers(request, id):
    context = {
        "info": get_object_or_404(Corridor, pk=id),
        "corridors": Corridor.objects.all(),
    }
    return render(request, "website/corridor.rivers.html", context)

def corridors_overview(request):
    context = {}
    return render(request, "website/corridors.overview.html", context)

def corridors(request):
    context = {
        "info": Page.objects.get(slug="fynbos-corridors"),
    }
    return render(request, "website/corridors.introduction.html", context)

def resources(request, slug=None):

    site = get_site(request)
    documents = Document.objects.filter(is_shapefile=False, site=site)
    if slug:
        documents = documents.filter(doc_type=slug.upper())

    context = {
        "documents": documents,
        "title": slug.capitalize(),
        "hide_main_container": True,
        "menu": "resources",
        "page": slug,
    }
    return render(request, "documents.html", context)

def calendar(request):

    site = get_site(request)

    page_info = Page.objects.get(site=site, slug="calendar", is_active=True)
    activities = ActivityCalendar.objects.filter(activity__site=site).select_related("activity").order_by("activity__position", "activity__name", "month")
    rows = {}
    monthly_totals = {m: 0 for m, _ in MONTH_CHOICES}
    for a in activities:
        rows.setdefault(a.activity, {})[a.month] = a
        monthly_totals[a.month] += a.intensity

    context = {
        "menu": "resources",
        "page_info": page_info,
        "garden": garden,
        "page": "resources",
        "months": MONTH_CHOICES,
        "rows": rows,
        "monthly_totals": monthly_totals,
        "slug": "calendar",
    }
    return render(request, "calendar.html", context)


# ACCOUNT FUNCTIONS

def user_login(request):
    redirect_url = reverse("planner")
    if request.GET.get("next"):
        redirect_url = request.GET.get("next")

    if request.user.is_authenticated:
        return redirect(redirect_url)

    garden = None
    if "garden_id" in request.COOKIES:
        garden = get_garden(request, request.COOKIES.get("garden_id"), silent_fail=True)

    if request.method == "POST":
        email = request.POST.get("email").lower()
        password = request.POST.get("password")
        user = authenticate(request, username=email, password=password)

        if user is not None:
            login(request, user)
            if garden:
                garden.user = user
                garden.save()
            messages.success(request, _("You are logged in."))
            return redirect(redirect_url)
        else:
            messages.error(request, _("We could not authenticate you, please try again."))

    context = {
        "garden": garden,
    }
    return render(request, "account/login.html", context)

def user_reset(request):

    if request.method == "POST":
        email = request.POST.get("email")
        user = User.objects.filter(email=email).first()
        site = get_site(request)

        if user:
            token = default_token_generator.make_token(user)
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            reset_url = f"https://{site.url}/account/reset/{uid}/{token}/"

            mailcontext = {
                "reset_url": reset_url,
                "user": user,
                "site": site,
            }
            sender = f'"{site.name}" <{site.email}>'

            msg_html = render_to_string("mailbody/password_reset.html", mailcontext)
            msg_plain = render_to_string("mailbody/password_reset.txt", mailcontext)

            send_mail(
                _("Password Reset Request"),
                msg_plain,
                sender,
                [user.email],
                fail_silently=False,
                html_message=msg_html,
            )
            messages.success(request, _("Check your email for reset instructions."))
        else:
            time.sleep(2)
            messages.warning(request, _("User was not found"))

    return render(request, "account/reset.html")

def user_reset_form(request, uidb64, token):

    try:
        uid = urlsafe_base64_decode(uidb64).decode()
        user = User.objects.get(pk=uid)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        user = None

    if user is not None and default_token_generator.check_token(user, token):
        if request.method == "POST":
            new_password = request.POST.get("password")
            user.set_password(new_password)
            user.save()
            messages.success(request, _("Your password has been set. You can now use it to log in."))
            return redirect("login")
        
    else:
        messages.error(request, _("The reset link is invalid or has expired."))
        return redirect("reset")

    return render(request, "account/reset.form.html")

def user_logout(request):
    logout(request)
    messages.warning(request, _("You are now logged out"))

    if "next" in request.GET:
        response = redirect(request.GET.get("next"))
    else:
        response = redirect("index")

    response.delete_cookie("garden_uuid")
    response.delete_cookie("garden_id")
    return response

def account_create(request):

    redirect_url = request.GET.get("next") if request.GET.get("next") else reverse("planner")
    if request.user.is_authenticated:
        return redirect(redirect_url)

    garden = None
    if "garden_id" in request.COOKIES:
        garden = get_garden(request, request.COOKIES.get("garden_id"), silent_fail=True)

    if request.method == "POST":

        email = request.POST.get("email").lower().strip()
        password = request.POST.get("password")
        name = request.POST.get("name")

        if User.objects.filter(username=email).exists():
            messages.error(request, _("An account with this e-mail already exists. Enter a different e-mail or log into your existing account."))
        elif email and password and name:
            user = User.objects.create_user(username=email, email=email, password=password)
            user.first_name = name
            user.save()

            if garden:
                garden.user = user
                garden.save()

            login(request, user)
            messages.success(request, _("Your account has been successfully created"))
            return redirect(redirect_url)

    context = {
        "garden": garden,
    }
    return render(request, "account/create.html", context)

@login_required
def account_form(request):

    user = request.user
    if request.method == "POST":

        email = request.POST.get("email").lower().strip()
        password = request.POST.get("password")
        name = request.POST.get("name")

        if User.objects.filter(username=email).exclude(pk=user.id).exists():
            messages.error(request, _("An account with this e-mail already exists. Enter a different e-mail or log into your other account."))
        elif email and name:
            user.email = email
            if "password" in request.POST and request.POST.get("password"):
                user.set_password(request.POST["password"])
            user.first_name = name
            user.save()
            login(request, user)
            messages.success(request, _("Information was saved."))
            return redirect("/account/")

    context = {
    }
    return render(request, "account/form.html", context)

@login_required
def account_gardens(request):
    site = get_site(request)
    if "id" in request.GET:
        # We use a redirect here so that the cookies are refreshed once have the actual garden page open 
        garden = get_garden(request, request.GET["id"])
        return redirect(reverse("planner", args=[garden.id]))
    context = {
        "gardens": Garden.objects_unfiltered.filter(user=request.user, site=site),
        "menu": "account",
        "page": "gardens",
    }
    return render(request, "account/gardens.html", context)

@login_required
def account(request):
    site = get_site(request)
    context = {
        "gardens": Garden.objects_unfiltered.filter(user=request.user, site=site),
        "menu": "account",
        "page": "account",
    }
    return render(request, "account/profile.html", context)

# END ACCOUNT FUNCTIONS

def organizations(request):
    site = get_site(request)
    context = {
        "info": Page.objects.get(site=site, slug="our-organisations"),
        "organizations": Organization.objects.filter(site=site),
        "page": "organizations",
        "menu": "about",
    }
    return render(request, "organizations.html", context)

def newsletter(request):
    site = get_site(request)
    if request.POST and "email" in request.POST:
        Newsletter.objects.create(email=request.POST.get("email"))
        messages.success(request, "Thank you! You have been registered for our newsletter.")
    context = {
        "info": Page.objects.get(site=site, slug="newsletter"),
        "page": "newsletter",
        "menu": "about",
    }
    return render(request, "newsletter.html", context)

def documents(request):
    context = {
        "documents": Document.objects.filter(is_active=True, type__in=[6,7]).order_by("name"),
    }
    return render(request, "website/documents.html", context)

def blogs(request):
    site = get_site(request)
    context = {
        "blogs": Page.objects.filter(is_active=True, site=site, page_type=2).order_by("-date"),
        "info": Page.objects.get(site=site, slug="blog"),
        "menu": "resources",
        "page": "blog",
    }
    return render(request, "blogs.html", context)

def blog(request, slug):
    info = Page.objects.get(slug=slug, is_active=True, site=get_site(request))
    context = {
        "info": info,
        "menu": "resources",
        "page": "blog",
    }
    return render(request, "blog.html", context)

def events(request):
    site = get_site(request)
    context = {
        "events": Page.objects.filter(is_active=True, site=site, page_type=3).order_by("-date"),
        "info": Page.objects.get(site=site, slug="events"),
        "menu": "join",
        "page": "events",
    }
    return render(request, "events.html", context)

def event(request, slug):
    info = Page.objects.get(slug=slug, is_active=True, site=get_site(request))
    context = {
        "info": info,
        "menu": "join",
        "page": "event",
    }
    return render(request, "event.html", context)

def carbon_report(request, id, planner=False):

    site = get_site(request)
    info = Garden.objects_unfiltered.get(pk=id)
    show_garden = True if info.is_active else False

    if not info.is_active and request.user.is_authenticated:
        if info.user and info.user == request.user:
            show_garden = True
        elif request.user.is_staff:
            show_garden = True
    elif planner and get_garden(request, id, silent_fail=True):
        show_garden = True

    if not show_garden:
        raise Http404("This garden was not found.")
    elif not info.is_active and not planner:
        if garden.progress.get("joined"):
            messages.warning(request, _("This garden is currently being reviewed and will be activated shortly. Thanks for being part of our corridor!"))
        else:
            messages.warning(request, _("This garden is not yet publicly available - this is a preview."))

    info = Page.objects.get(slug="carbon-report", is_active=True, site=site)

    # SRID 6933 (WGS 84 / Cylindrical Equal-Area). 
    # This projection is structurally designed to keep area measurements perfectly accurate globally. 
    # Transform to this and get the area.
    garden = Garden.objects_unfiltered.annotate(size=Area(Transform("geometry", 6933))).filter(pk=id).first()

    if request.method == "POST":
        if not garden.meta_data:
            garden.meta_data = {}
        if "trees" in request.POST:
            garden.meta_data["trees"] = request.POST.get("trees", None)
        elif "size" in request.POST:
            garden.meta_data["size"] = request.POST.get("size", None)
        garden.save()
        messages.success(request, _("Number of trees has been updated."))
        return redirect(request.get_full_path())

    TRIP_TO_CPT = 291 # kg co2
    TREE_CO2 = 33.7615 # kg per tree
    SOIL_CO2 = 0.242266 # kg per m2
    KM_CO2 = 0.16272 # kg of co2 per km in petrol car

    carbon_sequestered = 0
    if garden.meta_data and "trees" in garden.meta_data:
        trees = int(garden.meta_data["trees"])
        carbon_sequestered += trees * TREE_CO2 # kg per tree

    # We prioritize calculated size
    if garden.size:
        garden_size = garden.size.sq_m
    else:
        garden_size = int(garden.meta_data.get("size", 0)) if garden.meta_data else 0

    if garden_size:
        carbon_sequestered += SOIL_CO2*garden_size

    trips = carbon_sequestered / TRIP_TO_CPT
    kms = carbon_sequestered / KM_CO2

    context = {
        "info": info,
        "menu": "planner" if planner else "about",
        "page": "score",
        "tab": "carbon",
        "page_info": info,
        "info": garden,
        "carbon_sequestered": int(carbon_sequestered),
        "trips": trips,
        "kms": kms,
        "KM_CO2": KM_CO2,
        "garden_size": garden_size,
    }
    return render(request, "carbon.html", context)

def nursery(request, slug, garden=None, planner=False):
    site = get_site(request)
    info = Page.objects.get(page_type=Page.PageType.NURSERY, slug=slug, is_active=True, site=site)
    future_list = None
    has_hits = False
    species = None

    inventory = NurseryInventory.objects.filter(nursery=info, species__site=site)
    if "inventory" in request.GET:
        species = Species.objects.get(pk=request.GET["inventory"])
        inventory = inventory.filter(species=species)

    if garden:
        if not (garden := get_garden(request, garden)):
            return redirect("planner")
        future_list = Species.objects.filter(garden_plants__garden=garden, garden_plants__status="FUTURE")
        has_hits = inventory.filter(species__in=future_list).exists()

        if "my_plants_only" in request.GET:
            inventory = inventory.filter(species__in=future_list)

    context = {
        "info": info,
        "menu": "planner" if garden else "resources",
        "page": "resources",
        "page_info": info,
        "prices_present": NurseryInventory.objects.filter(nursery=info, price__isnull=False).exists(),
        "future_list": future_list,
        "inventory": inventory,
        "slug": "nursery",
        "planner": planner,
        "species": species,
        "has_hits": has_hits,

        # Because we have tabs above the <main>, we need to unround the top-left corner if the first tab is active
        "main_classes": "rounded-tl-none" if garden else None,
    }
    return render(request, "nursery.html", context)

# Restoration Garden Manager
def planner(request, id=None):
    site = get_site(request)
    info = Page.objects.get(slug="planner", is_active=True, site=site)
    garden = None

    if "my_garden" in request.POST:
        return redirect(reverse("planner", args=[request.POST["my_garden"]]))

    if "load_garden" in request.GET:
        # We use a redirect here so that the cookies are refreshed once have the actual garden page open 
        garden = get_garden(request, request.GET["load_garden"])
        return redirect(reverse("planner", args=[garden.id]))

    if id and not "new" in request.GET:
        garden = get_garden(request, id)
    elif not id and "garden_uuid" in request.COOKIES and not "new" in request.GET:
        cookie_garden = Garden.objects_unfiltered.filter(uuid=request.COOKIES["garden_uuid"])
        if cookie_garden:
            cookie_garden = cookie_garden[0]
            garden = get_garden(request, cookie_garden.id, silent_fail=True)

    if request.method == "POST" and "garden_name" in request.POST:
        if not request.user.is_authenticated:
            if User.objects.filter(email=request.POST.get("email")).exists():
                messages.warning(request, _("You already have an account. Please log in first and then create a new garden."))
                return redirect(reverse("login"))                             
            else:
                user = User.objects.create(first_name=request.POST.get("name"), email=request.POST.get("email"), username=request.POST.get("email"))
                login(request, user)
        else:
            user = request.user
        garden = Garden.objects.create(
            name = request.POST["garden_name"],
            is_user_created = True,
            is_active = False,
            site = site,
            progress = {"created": True},
            user = user,
        )

        response = redirect(reverse("planner_location", args=[garden.id]) + "?new_garden")
        garden = get_garden(request, garden.id)
        return response

    context = {
        "page_info": info,
        "page": "dashboard",
        "menu": "planner",
        "garden": garden,
        "species_present": GardenSpecies.objects.filter(garden=garden, status="PRESENT").count(),
        "species_future": GardenSpecies.objects.filter(garden=garden, status="FUTURE").count(),
        "score_present": get_garden_score(garden, "PRESENT") if garden else None,
        "score_future": get_garden_score(garden, "FUTURE") if garden else None,
        "planner_tab": "my_garden",
        "my_gardens": Garden.objects_unfiltered.filter(user=request.user, site=site) if request.user.is_authenticated else None,
        "hide_bottom_planner_menu": True if not garden else False,
    }

    # Cookie is not yet set but the garden is opened so let's update the context variable here manually
    if garden and garden.id != request.COOKIES.get("garden_id"):
        context.update({
            "GARDEN": garden,
            "GARDEN_ID": garden.id,
        })

    return render(request, "planner/index.html", context)

def planner_location(request, id):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    show_next_buttons = False

    if "reset_location" in request.GET:
        garden.location_file = None
        garden.geometry = None
        garden.save()

    if "confirm_location" in request.GET:
        messages.success(request, _("Your garden location was saved."))
        return redirect(reverse("planner", args=[garden.id]))

    if request.method == "POST" and request.FILES.get("file"):
        garden.location_file = request.FILES.get("file")
        garden.save()
        success, err = garden.process_location_file()
        if success:
            messages.success(request, _("Your KML file was uploaded. Please review and confirm the polygon below"))
            show_next_buttons = True
        else:
            messages.warning(request, err)

    if request.method == "POST" and "polygon_data" in request.POST:
        polygon_data = request.POST.get("polygon_data")

        if polygon_data:
            geojson_list = json.loads(polygon_data)

            polygons = []
            for feature in geojson_list:
                geom = geos.GEOSGeometry(json.dumps(feature["geometry"]))
                polygons.append(geom)

            # If multiple polygons, use MultiPolygon
            if len(polygons) == 1:
                garden.geometry = polygons[0]
            else:
                garden.geometry = geos.MultiPolygon(polygons)

            garden.progress["location"] = True
            garden.save()
            messages.success(request, _("Your garden location was saved."))
            return redirect(reverse("planner", args=[garden.id]))

    if "lat" in request.GET and "lng" in request.GET:
        lat = float(request.GET.get("lat"))
        lng = float(request.GET.get("lng"))
        garden.progress["location"] = True
        garden.geometry = geos.Point(lng, lat)
        if not garden.meta_data:
            garden.meta_data = {}
        garden.meta_data["exact_location"] = True if request.GET.get("exact_location", "") == "true" else False

        try:
            vegetation = site.vegetation_types_map
            point = geos.Point(x=lng, y=lat)
            veg = vegetation.spaces.get(geometry__intersects=point)
            veg = veg.get_vegetation_type()
            garden.vegetation_type = veg
            garden.save()
        except:
            veg = None
        garden.save()
        messages.success(request, _("Your garden location was saved."))
        return redirect(reverse("planner", args=[garden.id]))

    map_draw_polygon = False
    geom_type = None
    if garden.geometry:
        geom_type = garden.geometry.geom_type
    if request.GET.get("view") == "polygon" or geom_type == "Polygon" or geom_type == "MultiPolygon":
        map_draw_polygon = True

    context = {
        "menu": "planner",
        "page": "location",
        "planner_tab": "my_garden",
        "load_map": True,
        "info": Page.objects.get(site=site, slug="planner-location"),
        "garden": garden,
        "map_hide_save": True,
        "step": 1,
        "corridor_mask": get_corridor_mask(site),
        "show_next_buttons": show_next_buttons,
        "map_draw_polygon": map_draw_polygon,
        "active_step": 2,
    }
    return render(request, "planner/location.html", context)

def planner_target_species(request, id):

    site = get_site(request)
    targets = Page.objects.filter(site=site, page_type=Page.PageType.TARGET)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    if request.method == "POST":
        if "target" in request.POST:
            garden.targets.clear()
            for each in targets.filter(pk__in=request.POST.getlist("target")):
                garden.targets.add(each)
            garden.save()
            if "new_garden" in request.GET:
                return redirect(reverse("planner_suggestions", args=[garden.id]))
            else:
                messages.success(request, "Your target animal species have been saved. Explore our tools below to learn more about how to start and improve your garden!")
                return redirect(reverse("planner", args=[garden.id]))

    context = {
        "menu": "planner",
        "page": "target",
        "page_info": Page.objects.get(site=site, slug="planner-target-species"),
        "targets": targets,
        "garden": garden,
        "step": 3,
        "planner_tab": "my_garden",
    }
    return render(request, "planner/target_species.html", context)

def planner_site(request, id):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    features = Page.objects.filter(site=site, page_type__in=[Page.PageType.TARGET, Page.PageType.FEATURES])
    targets = Page.objects.filter(site=site, page_type=Page.PageType.TARGET)

    if request.method == "POST" and "feature" in request.POST:

        garden.site_features.clear()
        for each in features.filter(pk__in=request.POST.getlist("feature")):
            garden.site_features.add(each)

        garden.targets.clear()
        for each in targets.filter(pk__in=request.POST.getlist("target")):
            garden.targets.add(each)

        garden.progress["features"] = True
        garden.save()

        if "new_garden" in request.GET:
            return redirect(reverse("planner_target_species", args=[garden.id]) + "?new_garden")
        else:
            messages.success(request, "<i class='fa fa-check mr-2'></i>" + _("Your site features have been saved."))
            return redirect(reverse("planner", args=[garden.id]))

    context = {
        "menu": "planner",
        "page": "features",
        "page_info": Page.objects.get(site=site, slug="planner-site"),
        "garden": garden,
        "step": 2,
        "planner_tab": "my_garden",
        "load_tooltip": True,
        "feature_groups": Page.objects.filter(site=site, page_type=Page.PageType.FEATURE_GROUP),
        "active_step": 3,
        "targets": targets,
    }
    return render(request, "planner/site.html", context)

def planner_suggestions(request, id):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    species = Species.objects.filter(site=site) \
        .prefetch_related("features").all()

    view = request.GET.get("view")
    if view == "photos":
        species = species.select_related("photo")
    elif view == "photos-extended" or view == "photos-data":
        species = species.prefetch_related("photos").all()
    if view == "table-extended":
        species = species.prefetch_related("vegetation_types").all()
        species = species.prefetch_related("colors").all()

    filter_text = []
    if "feature" in request.GET:
        feature = SpeciesFeatures.objects.filter(pk__in=request.GET.getlist("feature"))
        for each in feature:
            filter_text.append(each)
        species = species.filter(features__in=feature)

    if "page_id" in request.GET:
        page = Page.objects.get(pk=request.GET["page_id"], site=site)
        species = species.filter(features__in=page.features.all())
        for each in page.features.all():
            filter_text.append(each)

    if "month" in request.GET:
        months = request.GET.getlist("month")
        species = species.filter(flowering__overlap=months)
        month_labels = ", ".join(str(dict(MONTH_CHOICES)[int(month)]) for month in months)
        filter_text.append(_("Flowering any of these months: ") + month_labels)
            
    if "vegetation_type" in request.GET:
        vegetation_type = VegetationType.objects.get(pk=request.GET["vegetation_type"], site=site)
        species = species.filter(vegetation_types=vegetation_type)
        filter_text.append(vegetation_type.name)
    else:
        vegetation_type = garden.vegetation_type

    # Check which features are linked to this garden
    # And also always select the vegetation type feature
    features = SpeciesFeatures.objects.filter(
        Q(page__garden_targets=garden) |
        Q(page__garden_site_features=garden) | 
        Q(pk=vegetation_type.feature_id)
    )

    # We combine the ones above with the site-wide feature if any
    features = features | site.features.all()

    score_subquery = (
        FeatureSiteScore.objects.filter(
            site=site,
            feature__in=features,
            feature__species=OuterRef("pk"),
        )
        .values("feature__species")
        .annotate(total=Sum("points"))
        .values("total")
    )

    # Annotate the species list with the subquery result
    species = species.annotate(
        total_points=Coalesce(Subquery(score_subquery), Value(0))
    ).order_by("-total_points")

    # We use this to create bars showing relative score
    max_points = species.aggregate(Max("total_points"))["total_points__max"]
    #if vegetation_type and species.exists():
    #    max_points += 1 # Add one because it will also meet the vegetation type parameter

    # Get the top 50 species only
    more_species_available = False
    species_count = species.count()
    if species_count > 50 and not "view_all" in request.GET:
        species_count = 50
        species = species[:species_count]
        more_species_available = True

    if "add_all" in request.GET:
        for each in species.all():
            try:
                GardenSpecies.objects.create(garden=garden, species=each, status="FUTURE")
            except:
                # If the species is already in the list there will be an error but it seems
                # too much to report this to the user.
                pass
        messages.success(request, _("The species have been added to your planting list."))
        return redirect(request.path)

    context = {
        "menu": "planner",
        "page": "suggestions",
        "title": _("Suggested plant list"),
        "garden": garden,
        "species_list": species,
        "species_count": species_count,
        "load_datatables": True,
        "vegetation_type": vegetation_type,
        "features": features,
        "max_points": max_points,
        "table_hide_vegetation": True,
        "table_hide_form": True,
        "table_show_score": True,
        "more_species_available": more_species_available,
        "in_garden_present": Species.objects.filter(garden_plants__garden=garden, garden_plants__status="PRESENT"),
        "in_garden_future": Species.objects.filter(garden_plants__garden=garden, garden_plants__status="FUTURE"),
        "hide_species_tabs": True,
        "filter_text": filter_text,
        "view": view,

        # Because we have tabs above the <main>, we need to unround the top-left corner if the first tab is active
        "main_classes": "rounded-tl-none" if view == "photos-data" or not view else None,
    }
    return render(request, "planner/plants.suggestions.html", context)

def planner_plants(request, id, status):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    plants_present = Species.objects.filter(garden_plants__garden=garden, garden_plants__status="PRESENT")
    plants_future = Species.objects.filter(garden_plants__garden=garden, garden_plants__status="FUTURE")

    if "done" in request.POST:
        garden.progress["plants"] = True
        garden.save()
        messages.success(request, "<i class='fa fa-check mr-2'></i>" + _("Your plant selection was saved! You can now add your garden to our corridor."))
        return redirect(reverse("planner", args=[garden.id]))

    if "delete" in request.POST:
        plant = Species.objects.get(pk=request.POST["delete"])
        GardenSpecies.objects.filter(garden=garden, species=plant, status=status).delete()
        msg = _("%(plant)s has been deleted.") % { "plant": str(plant) }
        msg += f" <a href='?undo_delete={plant.id}'>" + _("Undo") + "</a>"
        messages.success(request, msg)
        return redirect(request.path)

    if "undo_delete" in request.GET:
        plant = Species.objects.get(pk=request.GET["undo_delete"])
        GardenSpecies.objects.create(garden=garden, species=plant, status=status)
        messages.success(request, _("%(plant)s has been added.") % { "plant": str(plant) })
        return redirect(request.path)

    context = {
        "menu": "planner",
        "page": "plants",
        "tab": status,
        "title": _("My plant lists"),
        "garden": garden,
        "plants_present": plants_present,
        "plants_future": plants_future,
        "planner_tab": "my_plants",
        "active_step": 4,
    }
    return render(request, "planner/plants.html", context)

def planner_resources(request, id):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    context = {
        "menu": "planner",
        "garden": garden,
        "page": "resources",
        "title": _("Resources"),
    }
    return render(request, "planner/resources.html", context)

def planner_join(request, id):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    context = {
        "menu": "planner",
        "garden": garden,
        "page": "join",
        "title": _("Join us"),
    }
    return render(request, "planner/join.html", context)

def planner_nurseries(request, id):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    plants = Species.objects.filter(garden_plants__garden=garden, garden_plants__status="FUTURE")
    nurseries = Page.objects.filter(site=site, page_type=Page.PageType.NURSERY).order_by("name")
    nurseries = nurseries.annotate(
        stock_count=Count(
            "inventory__species",
            filter=Q(inventory__species__in=plants),
            distinct=True
        )
    )
    context = {
        "menu": "planner",
        "page": "resources",
        "title": _("Nurseries"),
        "garden": garden,
        "nurseries": nurseries,
        "page_info": Page.objects.get(site=site, slug="nurseries"),
        "slug": "nurseries",
        "plants": plants,
        "body_padding": True,

        # Because we have tabs above the <main>, we need to unround the top-left corner if the first tab is active
        "main_classes": "rounded-tl-none",
    }
    return render(request, "planner/nurseries.html", context)

def planner_plants_availability(request, id):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    plants = Species.objects.filter(garden_plants__garden=garden, garden_plants__status="FUTURE")
    inventory = NurseryInventory.objects.filter(nursery__site=site, species__in=plants).order_by("species__name", "unit__unit", "nursery__name")

    context = {
        "menu": "planner",
        "page": "resources",
        "title": _("Plant availability"),
        "garden": garden,
        "slug": "availability",
        "inventory": inventory,
        "body_padding": True,
    }
    return render(request, "planner/plants.availability.html", context)

def planner_plants_download(request, id):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    plants = Species.objects.filter(garden_plants__garden=garden, garden_plants__status="FUTURE")

    if request.method == "POST":
        wb = Workbook()
        ws = wb.active
        ws.title = "Species"

        headers = ["Species", "Common name", "Link"]
        bold_font = Font(bold=True)
        ws.append(headers)
        for col_idx, ignore in enumerate(headers, start=1):
            cell = ws.cell(row=1, column=col_idx)
            cell.font = bold_font

        for each in plants:
            url = f"https://{site.url}{each.get_absolute_url()}"
            ws.append([each.name, each.name_en, url])

        # Save workbook to in-memory bytes buffer
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)

        # Build response
        response = HttpResponse(
            output.read(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        response["Content-Disposition"] = 'attachment; filename="species.xlsx"'
        return response

    context = {
        "menu": "planner",
        "page": "resources",
        "title": _("Plants - download"),
        "garden": garden,
        "slug": "download",
        "plants": plants,
        "body_padding": True,
    }
    return render(request, "planner/plants.download.html", context)

def planner_score_overview(request, id):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    context = {
        "menu": "planner",
        "page": "score",
        "tab": "overview",
        "title": _("Score"),
        "garden": garden,
        "score_present": get_garden_score(garden, "PRESENT"),
        "score_future": get_garden_score(garden, "FUTURE") if GardenSpecies.objects.filter(garden=garden, status="FUTURE").exists() else None,

        # Because we have tabs above the <main>, we need to unround the top-left corner if the first tab is active
        "main_classes": "rounded-tl-none",
    }
    return render(request, "planner/score.overview.html", context)

def planner_score(request, id, status):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    if status == "PRESENT":
        species = Species.objects.filter(garden_plants__garden=garden, garden_plants__status=status)
        q_filter = Q(feature__species__garden_plants__garden_id=garden.id, feature__species__garden_plants__status=status)
    else:
        species = Species.objects.filter(garden_plants__garden=garden)
        q_filter = Q(feature__species__garden_plants__garden_id=garden.id)
    feature_species = {}
    flowering_failure = {}
    flowering_success = {}

    # Here we get all the species that are a hit for a particular feature
    for page in garden.targets.all():
        features = page.features.all()
        feature_species[page.id] = species.filter(features__in=page.features.all())
        score_minimum_flowering = int(page.meta_data.get("score_minimum_flowering", 0))

        if score_minimum_flowering:

            fails_check = []
            success_count = 12
            for month in range(1, 13):
                flowering_count = species.filter(flowering__contains=[month]).distinct().count()
                if flowering_count < score_minimum_flowering:
                    fails_check.append(MONTH_CHOICES[month - 1])  # month - 1 to match the index
                    success_count -= 1

            flowering_failure[page.id] = fails_check
            flowering_success[page.id] = success_count

    veg_type = garden.vegetation_type if garden.vegetation_type else site.vegetation_types.all().first()
    criteria = DiversityCriteria.objects.filter(vegetation_type=veg_type).annotate(
        species_count=Count(
            "feature__species",
            filter=q_filter,
            distinct=True
        )
    )

    if status == "PRESENT":
        bad_veg = VegetationType.objects.filter(site=site, is_negative=True, negative_points__isnull=False).annotate(
            total=Count("species__garden_plants", filter=Q(species__garden_plants__garden=garden, species__garden_plants__status=status))
        )
    else:
        # There isn't really a way to "remove" bad vegetation from a future scenario, so we are going to assume people WILL remove
        bad_veg = VegetationType.objects.filter(site=site, is_negative=True, negative_points__isnull=False).annotate(
            total=Value(0, output_field=IntegerField())
        )

    context = {
        "menu": "planner",
        "page": "score",
        "status": status,
        "garden": garden,
        "species_list": species,
        "feature_species": feature_species,
        "months": MONTH_CHOICES,
        "flowering_failure": flowering_failure,
        "flowering_success": flowering_success,
        "title": _("Future garden score card") if status == "FUTURE" else _("Current garden score card"),
        "scores": get_garden_score(garden, status),
        "diversity": criteria,
        "veg_type": veg_type,
        "bad_veg_types": bad_veg,
        "locally_indigenous": species.filter(vegetation_types=veg_type).count(),
    }
    return render(request, "planner/score.html", context)

def planner_events(request, id):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    context = {
        "menu": "planner",
        "page": "join",
        "slug": "events",
        "title": _("Events"),
        "garden": garden,
    }
    return render(request, "planner/underconstruction.html", context)

def contact(request):

    site = get_site(request)
    info = get_object_or_404(Page, slug="contact", is_active=True, site=site)

    if request.method == "POST":
        email = request.POST.get("email")
        name = request.POST.get("name")
        organization = request.POST.get("organization")
        message = request.POST.get("message")

        mailcontext = {
            "email": email,
            "name": name,
            "organization": organization,
            "message": message,
            "page": info,
        }
        sender = f'"{site.name}" <{site.email}>'

        msg_html = render_to_string("mailbody/message.html", mailcontext)
        msg_plain = render_to_string("mailbody/message.txt", mailcontext)

        send_mail(
            f"Message from {name} - {site}",
            msg_plain,
            sender,
            [sender],
            fail_silently=False,
            html_message=msg_html,
        )
        messages.success(request, _("Thanks, we have received your message! We will try to get back to you as soon as possible."))

    context = {
        "info": info,
        "title": info.name,
        "menu": "about",
        "slug": "contact",
        "design": "multicol" if "multicol" in request.GET else None,
        "photo": Photo.objects.filter(species__site=site, position=1).order_by("?").first(),
    }
    return render(request, "contact.html", context)


def planner_under_construction(request, id):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    context = {
        "menu": "planner",
        "page": "resources",
        "slug": "resources",
        "title": _("Resources"),
        "garden": garden,
    }
    return render(request, "planner/underconstruction.html", context)

def planner_profile(request, id, photos=False):

    site = get_site(request)

    if not id and "garden_id" in request.COOKIES:
        # We hard-coded the link from JOIN > REQUIREMENTS and use garden=0 because
        # we can't hard-code the garden ID. So if id = 0, let's pick it up from the 
        # cookie and redirect
        return redirect(reverse("planner_profile", args=[request.COOKIES["garden_id"]]))

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    if not request.user.is_authenticated:
        return redirect(reverse("login") + "?next=" + request.get_full_path())

    if request.method == "POST":
        error = False
        if photos:

            position = Photo.objects.filter(garden=garden).aggregate(Max("position"))["position__max"]
            if not position:
                position = 0

            for each in request.FILES.getlist("photos"):
                position += 1
                # Try to get the date from the EXIF data
                try:
                    image_file = each.read()
                    image = Image.open(io.BytesIO(image_file))
                    exif_data = image._getexif()
                    photo_date = timezone.now()

                    # Auto-rotate based on EXIF Orientation
                    orientation = None
                    if exif_data:
                        orientation = exif_data.get(274)  # 274 is the Orientation tag
                        if orientation:
                            if orientation == 2:
                                image = ImageOps.mirror(image)
                            elif orientation == 3:
                                image = image.rotate(180, expand=True)
                            elif orientation == 4:
                                image = ImageOps.mirror(image.rotate(180, expand=True))
                            elif orientation == 5:
                                image = ImageOps.mirror(image.rotate(-90, expand=True))
                            elif orientation == 6:
                                image = image.rotate(-90, expand=True)
                            elif orientation == 7:
                                image = ImageOps.mirror(image.rotate(90, expand=True))
                            elif orientation == 8:
                                image = image.rotate(90, expand=True)
                        # After rotation, save back to bytes so the saved file uses corrected orientation
                        buf = io.BytesIO()
                        image_format = image.format or "JPEG"
                        image.save(buf, format=image_format)
                        buf.seek(0)
                        each = SimpleUploadedFile(each.name, buf.read(), content_type=each.content_type)

                        for tag_id, value in exif_data.items():
                            tag = TAGS.get(tag_id, tag_id)
                            if tag == "DateTimeOriginal":
                                # Convert the EXIF date string to a datetime object
                                try:
                                    photo_date = timezone.datetime.strptime(value, "%Y:%m:%d %H:%M:%S")
                                except ValueError:
                                    photo_date = timezone.now()  # Fallback to today's date if parsing fails
                                    messages.warning(request, f"Photo date was not found for {each.name} - using today's date. Please change if needed.")

                    else:
                        pass
                        #messages.warning(request, f"Photo date was not found for {each.name} - using today's date. Please change if needed.")

                    Photo.objects.create(
                        author = request.POST["photographer"],
                        image = each,
                        date = photo_date,
                        position = position,
                        garden = garden,
                        source = "upload",
                        license_code = request.POST["license"],
                    )
                except Exception as e:
                    error = True
                    messages.warning(request, f"Please note that the image '{each.name}' was not uploaded successfully. Error: {e}")

            if not garden.progress.get("photos") and garden.photos.all():
                garden.progress["photos"] = True
                garden.save()

            if error:
                return redirect(request.get_full_path())
            else:
                messages.success(request, _("Your photos have been saved."))
                return redirect(reverse("planner", args=[garden.id]))

        else:
            garden.name = request.POST["name"]
            garden.description = request.POST.get("description")
            garden.garden_type = request.POST["type"]
            if garden.description:
                garden.progress["profile"] = True
            else:
                garden.progress.pop("profile", None)
            garden.save()
            messages.success(request, _("Your profile has been saved. You can now preview your profile or add photos first."))
            return redirect(reverse("planner", args=[garden.id]))

    context = {
        "menu": "planner",
        "page": "photos" if photos else "profile",
        "slug": "profile",
        "title": _("Manage your garden profile") if not photos else _("Garden photos"),
        "garden": garden,
        "garden_types": Garden.GardenType,
        "photos": photos,
        "licenses": Photo.LICENSE_CHOICES,
        "active_step": 7 if photos else 6,
    }
    return render(request, "planner/profile.html", context)

def planner_profile_photo(request, id, photo):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    if not request.user.is_authenticated:
        return redirect(reverse("login") + "?next=" + request.get_full_path())

    photo = Photo.objects.get(pk=photo, garden=garden)

    if request.method == "POST":
        if "delete" in request.POST:
            photo.delete()
            messages.success(request, "Photo was removed")

            if not garden.photos.all():
                garden.progress.pop("photos", None)
                garden.save()

        else:
            photo.author = request.POST["photographer"]
            photo.license_code = request.POST["license"]
            photo.save()
            messages.success(request, "Information was saved.")
        return redirect(reverse("planner_profile_photos", args=[garden.id]))

    context = {
        "menu": "planner",
        "page": "join",
        "slug": "profile",
        "title": _("Garden photos"),
        "garden": garden,
        "photo": photo,
        "photos": True,
        "licenses": Photo.LICENSE_CHOICES,
        "body_padding": True,
    }
    return render(request, "planner/profile.photo.html", context)

def planner_certification(request, id):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    context = {
        "menu": "planner",
        "page": "join",
        "slug": "certification",
        "title": _("Certify your garden"),
        "garden": garden,
    }
    return render(request, "planner/underconstruction.html", context)

def planner_support(request, id):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    context = {
        "menu": "planner",
        "page": "join",
        "slug": "support",
        "title": _("Support for your garden"),
        "garden": garden,
    }
    return render(request, "planner/underconstruction.html", context)

def planner_requirements(request, id):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    if request.method == "POST":
        garden.progress["requirements"] = True
        garden.save()
        messages.success(request, _("Thanks for committing to support our restoration work through your garden."))
        return redirect(reverse("planner", args=[garden.id]))

    page = get_object_or_404(Page, slug="requirements", is_active=True, site=site)

    context = {
        "menu": "planner",
        "slug": "requirements",
        "page": "requirements",
        "title": _("Requirements"),
        "garden": garden,
        "info": page,
        "photo": page.photo,
        "active_step": 5,
    }
    return render(request, "planner/requirements.html", context)

def planner_activate(request, id):

    site = get_site(request)

    if not (garden := get_garden(request, id)):
        return redirect("planner")

    if request.method == "POST":
        garden.published_at = timezone.now()
        if not garden.garden_number:
            number = Garden.objects_unfiltered.filter(site=site, garden_number__isnull=False).aggregate(Max("garden_number"))["garden_number__max"]
            garden.garden_number = number + 1
        garden.progress["joined"] = True
        garden.save()

        mailcontext = {
            "garden": garden,
            "site": site,
        }
        msg_html = render_to_string("mailbody/newgarden.html", mailcontext)
        msg_plain = render_to_string("mailbody/newgarden.txt", mailcontext)

        sender = f'"{site.name}" <{site.email}>'
        recipient = sender

        send_mail(
            "New garden activated: " + garden.name,
            msg_plain,
            sender,
            [recipient],
            html_message=msg_html,
        )

        response = redirect(request.path)
        return response

    if "deactivate" in request.GET and garden.published_at:
        garden.published_at = None
        garden.is_active = False
        garden.progress.pop("joined", None)
        garden.save()
        response = redirect(request.path)
        return response

    context = {
        "menu": "planner",
        "slug": "activate",
        "page": "join",
        "title": _("Activate your garden"),
        "garden": garden,
        "info": get_object_or_404(Page, slug="requirements", is_active=True, site=site),
        "active_step": 8,
    }
    return render(request, "planner/activate.html", context)

# END OF PLANNER

def shapefile_zip(request, id):
    info = Document.objects.get(pk=id)

    zip_buffer = io.BytesIO()

    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
        attachments = Attachment.objects.filter(attached_to=info)
        
        for attachment in attachments:
            file_to_add = attachment.file
            zip_file.writestr(file_to_add.name, file_to_add.read())
    
    # Set the buffer's position to the beginning so it can be read from the start
    zip_buffer.seek(0)
    
    response = HttpResponse(zip_buffer, content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="{info.name}.zip"'
    
    return response

def set_cookie(request):
    response = redirect(request.GET["redirect"])
    response.set_cookie("site", request.GET["site"])
    return response

def favicon(request):
    site = get_site(request)
    logo = site.logo.thumbnail.path
    with open(logo, "rb") as logo_file:
        return HttpResponse(logo_file.read(), content_type="image/png")

# CONTROL PANEL

@staff_member_required
def controlpanel(request):

    context = {
        "controlpanel": True,
        "menu": "index",
        "colors": Color.objects.all(),
    }
    return render(request, "controlpanel/index.html", context)

@staff_member_required
def controlpanel_pages(request):

    site = get_site(request)
    page_type = int(request.GET["type"])
    pages = Page.objects.filter(site=site, page_type=page_type)
    menu = "content"
    if page_type in [4,5,6]:
        menu = "planner"

    if "delete" in request.POST:
        info = pages.get(pk=request.POST["delete"])
        log_action(request, Log.LogAction.DELETE, f"Page: {info.name}")
        info.is_active = False
        info.save()
        messages.success(request, _("Removal was successful"))
        return redirect(request.get_full_path())

    if "ordering" in request.GET:
        # The ordering is not necessarily set, so we will load the numbers
        # in case they are missing
        last_position = 0
        for each in pages:
            if not each.position:
                each.position = last_position + 1
                each.save()
            last_position = each.position

        if request.method == "POST":
            for each in pages:
                label = f"order_{each.id}"
                position = request.POST.get(label)
                each.position = position
                each.save()
            messages.success(request, "New positions were saved.")
            return redirect(request.get_full_path())

    context = {
        "controlpanel": True,
        "menu": menu,
        "page_type": page_type,
        "pages": pages,
        "title": Page.PageType(page_type).label,
    }
    return render(request, "controlpanel/pages.html", context)

@staff_member_required
def controlpanel_page(request, id=None):

    menu = "content"
    site = get_site(request)
    action = Log.LogAction.CREATE

    info = Page()
    if id:
        info = Page.objects.get(pk=id, site=site)
        action = Log.LogAction.UPDATE
        page_type = info.page_type
        title = _("Edit") + f": {info.name}"
    else:
        page_type = int(request.GET["type"])

    if page_type in [4,5,6]:
        menu = "planner"

    features = None
    if page_type in [4,5]:
        features = SpeciesFeatures.objects.filter(site=site)

    photos = False
    species = False
    if "photos" in request.GET:
        photos = True

        title = _("Photos") + f": {info.name}"
        if "delete_photo" in request.GET:
            photo = Photo.objects.get(pk=request.GET["delete_photo"])
            info.photos.remove(photo)
            messages.success(request, "Photo was removed from the page.")
            return redirect(request.path)

        if request.method == "POST":

            if "photo" in request.POST:
                info.photos.add(Photo.objects.get(pk=request.POST["photo"]))
                messages.success(request, "Photo was added to the page.")
                return redirect(request.get_full_path())

    elif "species" in request.GET:
        # For nurseries we can manage which species are stocked
        species = True
        errors = []

        title = _("Species") + f": {info.name}"
        if "delete_species" in request.GET:
            NurseryInventory.objects.filter(nursery=info, pk=request.GET["delete_species"]).delete()
            messages.success(request, _("Species was removed."))
            return redirect(request.path + "?species")
        elif "add_species" in request.GET:
            NurseryInventory.objects.create(nursery=info, species_id=request.GET["add_species"])
            messages.success(request, _("Species was added"))
            return redirect(request.path + "?species")
        elif request.method == "POST":
            if request.POST.get("delete_all"):
                NurseryInventory.objects.filter(nursery=info).delete()
                messages.success(request, _("All items were removed."))
                return redirect(request.path + "?species")
            if request.POST.get("species_list"):
                skip_success = False
                for each in request.POST.get("species_list").split("\n"):
                    species = Species.objects.filter(name=each.strip())
                    if species:
                        info.species.add(species.first())
                    else:
                        messages.error(request, _("The following species was not found: ") + each)
                        skip_success = True
                if not skip_success:
                    messages.success(request, _("Species have been added"))
                return redirect(request.path + "?species")
            elif request.FILES.get("file"):
                uploaded = request.FILES.get("file")

                try:
                    # Read file into pandas. Use BytesIO so it works with InMemoryUploadedFile.
                    content = uploaded.read()
                    df = pd.read_excel(io.BytesIO(content))
                except Exception as e:
                    msg = _("Failed to read Excel file. Make sure you save this as an Excel file — use the template if needed. Error: %(err)s") % {"err": str(e)}
                    return HttpResponseBadRequest(msg)

                cols_lower_map = {col.lower().strip(): col for col in df.columns}
                missing = {"species", "unit", "price", "available"} - set(cols_lower_map.keys())
                if missing:
                    missing_list = ", ".join(sorted(missing))
                    msg = _("Missing columns: %(cols)s") % {"cols": missing_list}
                    return HttpResponseBadRequest(msg)

                name_col = cols_lower_map["species"]
                price_col = cols_lower_map["price"]
                unit_col = cols_lower_map["unit"]
                available_col = cols_lower_map["available"]
                all_species = []

                for idx, row in df.iterrows():
                    name = row.get(name_col).strip()
                    try:
                        price = float(row.get(price_col))
                        price = None if math.isnan(price) else price
                        unit = row.get(unit_col).strip()
                    except Exception:
                        price = None
                        unit = None
                    species = None
                    try:
                        available = row.get(available_col).strip().lower()
                        if available == "yes":
                            available = True
                        elif available == "no":
                            available = False
                        else:
                            available = None
                    except:
                        available = None
                    try:
                        species = Species.objects.get(name=name)
                    except:
                        error = _("The following species was not found in our database: %(name)s") % {"name": name}
                        if error not in errors:
                            errors.append(error)
                    if unit:
                        try:
                            unit = InventoryUnit.objects.get(unit__iexact=unit, site=site)
                        except:
                            errors.append(_("The following unit was not found in our database: %(unit)s (species: %(name)s)") % {"unit": unit, "name": name})
                            unit = None
                    if species and unit and price:
                        NurseryInventory.objects.create(nursery=info, species=species, unit=unit, price=price, in_stock=available)
                        all_species.append(species)
                    elif species and species not in all_species:
                        NurseryInventory.objects.create(nursery=info, species=species, in_stock=available)
                        all_species.append(species)
                info.meta_data["inventory_last_update"] = timezone.now().date().isoformat()
                info.save()
                if errors:
                    for error in errors:
                        messages.error(request, error)
                return redirect(request.path + "?species")
    else:
        if request.method == "POST":
            info.name = request.POST["name"] 
            info.content = quill_cleanup(request.POST.get("description"))
            info.slug = request.POST.get("slug")
            if not info.id:
                position = Page.objects.filter(page_type=page_type, site=site).aggregate(Max("position"))["position__max"]
                if not position:
                    position = 0
                info.position = position + 1

            info.page_type = page_type
            info.format = "HTML"
            info.is_active = True if request.POST.get("is_active") == "1" else False
            info.site = site

            if "multicol" in request.POST and request.POST["multicol"] == "1":
                info.meta_data["design"] = "multicol"
            elif "design" in info.meta_data:
                del info.meta_data["design"]

            if request.POST.get("next"):
                info.meta_data["next"] = request.POST["next"]
                info.meta_data["next_link"] = request.POST["next_link"]
            elif "next" in info.meta_data:
                del info.meta_data["next"]
                del info.meta_data["next_link"]

            if request.POST.get("hide_title"):
                info.meta_data["hide_title"] = request.POST["hide_title"]
            elif "hide_title" in info.meta_data:
                del info.meta_data["hide_title"]

            if request.POST.get("hide_quill"):
                info.meta_data["hide_quill"] = request.POST["hide_quill"]
            elif "hide_quill" in info.meta_data:
                del info.meta_data["hide_quill"]

            if "url" in request.POST:
                info.meta_data["url"] = request.POST.get("url")

            if "byline" in request.POST:
                info.meta_data["byline"] = request.POST.get("byline")

            if "date" in request.POST and request.POST["date"]:
                info.date = request.POST["date"]

            if request.FILES.get("image"):
                info.image = request.FILES.get("image")

            if page_type == 4:
                if request.POST.get("minimum_species"):
                    info.meta_data["score_minimum_species"] = request.POST["minimum_species"]
                elif "score_minimum_species" in info.meta_data:
                    del info.meta_data["score_minimum_species"]
                if request.POST.get("minimum_flowering"):
                    info.meta_data["score_minimum_flowering"] = request.POST["minimum_flowering"]
                elif "score_minimum_flowering" in info.meta_data:
                    del info.meta_data["score_minimum_flowering"]
                info.meta_data["target_type"] = request.POST["target_type"]

            info.save()
            log_action(request, action, f"Page: {info.name}")

            if page_type in [4,5]:
                info.features.clear()
                for each in request.POST.getlist("features"):
                    info.features.add(SpeciesFeatures.objects.get(pk=each))

            if page_type in [8]:
                info.linked.clear()
                for each in request.POST.getlist("linked"):
                    info.linked.add(Page.objects.get(pk=each))

            messages.success(request, _("Information was saved."))
            if request.GET.get("redirect"):
                return redirect(request.GET.get("redirect"))
            else:
                url = reverse("controlpanel_pages") + "?type=" + str(page_type)
                if "plain" in request.GET:
                    url = f"{url}&plain"
                return redirect(url)

    quill = True
    if "plain" in request.GET:
        quill = False
    if info and info.meta_data and "hide_quill" in info.meta_data:
        quill = False
        # When showing in plain text we want to remove any remnants of Quill text
        info.content_html = quill_cleanup(info.content_html)

    context = {
        "controlpanel": True,
        "menu": menu,
        "info": info,
        "title": Page.PageType(page_type).label if not info.id else title,
        "quill": quill,
        "page_type": page_type,
        "photos": photos,
        "species": species,
        "features": features,
        "feature_pages": Page.objects.filter(site=site, page_type=Page.PageType.FEATURES),
        "load_select2": True if page_type in [4,5,8] or species else False,
    }
    return render(request, "controlpanel/page.html", context)


@staff_member_required
def controlpanel_gardens(request):

    site = get_site(request)
    view = request.GET.get("view")
    gardens = Garden.objects_unfiltered.filter(site=site).annotate(plants_count=Count("plants"))

    if not view:
        gardens = gardens.filter(is_active=True)
    elif view == "pending":
        gardens = gardens.filter(is_active=False, published_at__isnull=False)
    elif view ==  "development":
        gardens = gardens.filter(is_active=False, published_at=None, plants_count__gt=0)
    elif view == "created":
        gardens = gardens.filter(is_active=False, published_at=None, plants_count=0)
    elif view == "email":
        gardens = gardens.filter(pk__in=request.GET.getlist("garden"))

    main_classes = None
    if not view:
        main_classes = "rounded-tl-none"
    elif view == "email":
        main_classes = "rounded-tr-none"

    if request.method == "POST":
        for garden in gardens:
            subject = request.POST["subject"]
            message = request.POST["message"]
            recipient = garden.user.email

            replacements = {
                "NAME": garden.user.first_name,
                "GARDEN_LINK": "https://" + site.url + garden.get_absolute_url(),
                "GARDEN_ACTIVATE_LINK": "https://" + site.url + reverse("planner_requirements", args=[garden.id]),
                "GARDEN": garden.name,
            }

            for old, new in replacements.items():
                message = message.replace(old, new)
                subject = subject.replace(old, new)

            if "test" in request.POST:
                recipient = request.user.email

            mailcontext = {
                "message": message,
            }
            sender = f'"{site.name}" <{site.email}>'
            recipient = f'"{garden.user.first_name}" <{recipient}>'

            msg_html = render_to_string("mailbody/message.blank.html", mailcontext)

            send_mail(
                subject,
                message,
                sender,
                [recipient],
                fail_silently=False,
                html_message=msg_html,
            )
            messages.success(request, (f"Mail sent to: {garden.user.first_name}"))

            if "test" in request.POST:
                break

    context = {
        "controlpanel": True,
        "menu": "gardens",
        "gardens": gardens,
        "load_datatables": True,
        "datatable_order": 5,
        "main_classes": main_classes,
    }
    return render(request, "controlpanel/gardens.html", context)

@staff_member_required
def controlpanel_garden(request, id=None):

    info = Garden()
    if id:
        info = Garden.objects_unfiltered.get(pk=id)
        action = Log.LogAction.UPDATE

    site = get_site(request)
    action = Log.LogAction.CREATE

    if request.method == "POST":
        info.name = request.POST["name"]
        info.contact_name = request.POST.get("contact_name")
        info.contact_email = request.POST.get("contact_email")
        info.contact_phone = request.POST.get("contact_phone")
        info.description = request.POST.get("description")
        info.user_id = request.POST.get("user")
        info.is_active = True if request.POST.get("is_active") == "1" else False
        info.site = site
        info.garden_number = request.POST.get("garden_number") if request.POST.get("garden_number") else None

        uploaded_file = request.FILES.get("file")
        if uploaded_file:
            info.location_file = uploaded_file

        info.save()
        log_action(request, action, f"Garden: {info.name}")

        messages.success(request, _("Information was saved."))

        if uploaded_file:
            success, err = info.process_location_file()
            if not success:
                messages.warning(request, err)

        if "redirect" in request.GET:
            return redirect(request.GET["redirect"])
        return redirect(reverse("controlpanel_gardens"))

    context = {
        "controlpanel": True,
        "menu": "gardens",
        "info": info,
        "title": _("Edit garden") + ": " + info.name if info.id else _("Add garden"),
        "users": User.objects.all(),
    }
    return render(request, "controlpanel/garden.html", context)

@staff_member_required
def controlpanel_garden_photos(request, id):

    info = Garden.objects_unfiltered.get(pk=id)

    context = {
        "controlpanel": True,
        "menu": "gardens",
        "info": info,
        "title": _("Edit photos") + ": " + info.name,
    }
    return render(request, "controlpanel/garden.photos.html", context)

@staff_member_required
def controlpanel_garden_photo(request, garden, id):
    site = get_site(request)
    info = Photo.objects.get(pk=id, garden__site=site)

    if "delete" in request.POST:
        url = reverse("controlpanel_garden_photos", args=[info.garden.id])
        log_action(request, Log.LogAction.DELETE, f"Photo #{info.id}")
        info.delete()
        messages.success(request, _("The photo was deleted"))
        return redirect(url)
    elif "rotate" in request.POST:
        storage = info.image.storage
        orig_name = info.image.name
        with storage.open(orig_name, "rb") as f:
            img = Image.open(f)
            img = img.rotate(-90, expand=True)

            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=85)
            buf.seek(0)

        new_filename = f"{uuid.uuid4().hex}.jpg"
        info.image.save(new_filename, ContentFile(buf.read()))
        messages.success(request, _("The photo was rotated"))
        log_action(request, Log.LogAction.UPDATE, f"Photo #{info.id} was rotated")
        return redirect(request.path)
    elif request.method == "POST":
        info.description = request.POST.get("description")
        info.author = request.POST.get("author")
        info.position = request.POST.get("position")
        info.license_code = request.POST["license"]
        info.save()
        messages.success(request, _("The information was saved."))
        log_action(request, Log.LogAction.UPDATE, f"Photo #{info.id}")

    context = {
        "info": info,
        "licenses": Photo.LICENSE_CHOICES,
        "controlpanel": True,
        "menu": "gardens",
    }
    return render(request, "controlpanel/photo.html", context)

@staff_member_required
def controlpanel_documents(request):

    site = get_site(request)
    documents = Document.objects.filter(site=site, is_shapefile=False)
    if "type" in request.GET and request.GET["type"]:
        documents = documents.filter(doc_type=request.GET["type"])

    types = Document.DOC_TYPES
    context = {
        "controlpanel": True,
        "menu": "documents",
        "documents": documents,
        "title": _("Documents"),
        "type": request.GET.get("type"),
        "doc_types": types,
        "type_label": types.get(request.GET.get("type")),
    }
    return render(request, "controlpanel/documents.html", context)

@staff_member_required
def controlpanel_document(request, id=None, tab=None):

    info = Document()
    site = get_site(request)
    action = Log.LogAction.CREATE

    if id:
        info = Document.objects.get(pk=id, site=site)
        action = Log.LogAction.UPDATE
    elif "type" in request.GET:
        info.doc_type = request.GET["type"]

    if "delete" in request.GET:
        file = Attachment.objects.get(pk=request.GET["delete"], attached_to=info)
        file.delete()
        messages.success(request, _("The file was deleted."))
        return redirect(request.path)

    if request.method == "POST" and not tab:
        info.name = request.POST["name"]
        info.author = request.POST["author"]
        info.url = request.POST.get("url")
        info.doc_type = request.POST["doc_type"]
        info.description = request.POST.get("description")
        info.is_active = True if request.POST.get("is_active") == "1" else False
        info.is_shapefile = False
        info.site = site
        if request.FILES.get("cover"):
            info.cover_image = request.FILES.get("cover")
        info.save()
        log_action(request, action, f"Document: {info.name}")

        if action == Log.LogAction.CREATE and info.doc_type != "LINK":
            messages.success(request, _("The document was saved. You can now upload the relevant files."))
            return redirect(reverse("controlpanel_document_files", args=[info.id]))
        else:
            messages.success(request, _("Information saved."))
            return redirect(reverse("controlpanel_documents") + f"?type={info.doc_type}")

    if request.method == "POST" and tab == "files":
        uploaded_files = request.FILES.getlist("file")
        if uploaded_files:

            for uploaded_file in uploaded_files:
                file = Attachment.objects.create(file=uploaded_file, attached_to=info)

            if info.doc_type == "SPECIES_LIST":
                messages.success(request, _("File upload successful. Please review the file contents below and import the species if all looks good."))
                return redirect(reverse("controlpanel_document_species", args=[info.id]) + "?file=" + str(file.id))
            else:
                messages.success(request, _("File upload successful. You can manage them below."))
                return redirect(request.path)

    context = {
        "controlpanel": True,
        "menu": "documents",
        "info": info,
        "doc_types": Document.DOC_TYPES,
        "tab": tab,
        "other_characteristics": OTHER_CHARACTERISTICS,
        "features": SpeciesFeatures.objects.all(),
    }
    return render(request, "controlpanel/document.html", context)

@staff_member_required
def controlpanel_document_species(request, id):
    info = Document.objects.get(pk=id)
    file_info = Attachment.objects.get(attached_to=info, pk=request.GET["file"])
    site = get_site(request)

    file = file_info.file
    header_names = []
    existing_features = []
    nonexisting_features = []
    features = {}
    other_characteristics = OTHER_CHARACTERISTICS
    error = None
    synonyms = dict(SpeciesSynonym.objects.values_list("name", "species__name"))

    try:
        # We assume 2 sheets; one Meta Data followed by Plants; we read the 2nd
        # We assume a top-row which is not actually the header; let's drop it (header=1)
        df = pd.read_excel(file, sheet_name=1, header=1)

        # Strip all the column names
        df.columns = df.columns.str.strip()
        header_names = df.columns.tolist()

    except Exception as e:
        error = _("There was a problem reading this file. Are you sure it is formatted correctly? The following error occurred: ") + "<br><strong>" + str(e) + "</strong>"
        messages.error(request, error)

    if header_names:

        MONTH_NAME_TO_ID = {
            "jan": 1,
            "feb": 2,
            "mar": 3,
            "apr": 4,
            "may": 5,
            "jun": 6,
            "jul": 7,
            "aug": 8,
            "sep": 9,
            "oct": 10,
            "nov": 11,
            "dec": 12,
        }

        for each in header_names:
            if each in other_characteristics:
                existing_features.append(each)
            elif feature := SpeciesFeatures.objects.filter(name__iexact=each).first():
                existing_features.append(each)
                features[each] = feature
            else:
                nonexisting_features.append(each)

    if request.method == "POST":
        vegetation_type = None
        if request.POST.get("vegetation_type"):
            vegetation_type = VegetationType.objects.get(pk=request.POST["vegetation_type"])
        SpeciesVegetationTypeLink.objects.filter(file=file_info).delete()
        FileLog.objects.filter(file=file_info).delete()

        # Same for plant colors
        if "Colour (flower)" in existing_features:
            colors = {}
            for each in Color.objects.all():
                colors[each.name] = each

        try:
            for index,row in df.iterrows():

                name = row["Name"].strip()
                if name.lower() in synonyms:
                    name = synonyms[name.lower()]

                # Only process if there are at least 2 words
                if len(name.split()) >= 2:

                    genus = Genus.objects.filter(name=name.split()[0])
                    if genus:
                        genus = genus[0]
                    else:
                        genus = Genus.objects.create(name=name.split()[0])

                    species = Species.objects.filter(name=name)
                    if species:
                        species = species[0]
                    else:
                        species = Species.objects.create(
                            name = name,
                            genus = genus,
                        )

                    # We store this link in a table so we can trace it back...
                    if vegetation_type:
                        SpeciesVegetationTypeLink.objects.create(
                            species = species,
                            vegetation_type = vegetation_type,
                            file = file_info,
                        )

                        # And we mark the actual species as belonging to this vegetation type
                        species.vegetation_types.add(vegetation_type)

                        # And make sure this is activated for the current site
                        species.site.add(site)

                    must_save = False
                    has_colors = False
                    has_flowering = False

                    if "Link" in existing_features:
                        link = row["Link"].strip()
                        links = species.links or []
                        if link not in links:
                            links.append(link)
                            species.links = links
                            must_save = True

                    if "Colour (flower)" in existing_features and isinstance(row["Colour (flower)"], str):
                        color_list = row["Colour (flower)"]
                        for each in color_list.split(","):
                            color = each.strip().lower()
                            if color in colors:
                                species.colors.add(colors[color])
                                has_colors = True
                            else:
                                messages.warning(request, _("The color was not found:") + " " + color + " - " + species.name)

                    if "Time (flowering)" in existing_features and isinstance(row["Time (flowering)"], str):
                        months = []
                        month_list = row["Time (flowering)"]
                        for each in month_list.split(","):
                            month = each.strip().lower()
                            if month:
                                if month in MONTH_NAME_TO_ID:
                                    months.append(MONTH_NAME_TO_ID[month])
                                    has_flowering = True
                                else:
                                    messages.warning(request, _("The month was not found:") + " - <strong>" + month + "</strong> - " + species.name)

                        if months:
                            species.flowering = months
                            must_save = True

                    if must_save:
                        species.save()

                    # We store all the features and log this
                    log = FileLog.objects.create(file=file_info, species=species, user=request.user, colors=has_colors, flowering=has_flowering)
                    for each in existing_features:
                        if each not in other_characteristics:
                            feature = row[each];
                            if isinstance(feature, str):
                                feature = feature.strip().lower()
                            if feature == "x" or feature == "yes":
                                species.features.add(features[each])
                                log.features.add(features[each])

            return redirect(reverse("controlpanel_species_list") + "?import=true&file=" + request.GET["file"])

        except Exception as e:
            error = _("There was a problem with this file. Are you sure it is formatted correctly? See below the error: ") + str(e)
            messages.error(request, error)

    results = []
    alerts = []
    new_species = []
    species_count = 0
    if not error:
        if len(df) > 200:
            df = df[:200]
            messages.warning(request, _("Your spreadsheet has more rows, but we only show 200 below. When you import them, ALL records will be imported"))
        try:
            required_columns = ["Name"]
            missing_columns = [col for col in required_columns if col not in df.columns]
            
            if missing_columns:
                missing_str = ", ".join(missing_columns)
                found_str = ", ".join([f"'{col}'" for col in df.columns]) if not df.columns.empty else _("None")
                
                error = _("Your file is missing required columns: ") + f"<strong>{missing_str}</strong>.<br>"
                error += _("The following column names were found instead: ") + f"<strong>{found_str}</strong>.<br><br>"
                error += _("Please ensure your file matches the template exactly. Remember that we expect one top row which groups the headers (and which we do NOT analyse), followed by the header names on row 2).")
                
                messages.error(request, error)

            if not error:
                for index, row in df.iterrows():
                    # Handle NaN or empty values cleanly
                    name = row["Name"]
                    if pd.isna(name) or str(name).strip() == "":
                        alerts.append(_("Row skipped: Name field is empty."))
                        results.append("✖️")
                        continue

                    name = str(name).strip()
                    name_words = name.split()
                    exists = False
                    synonym = False
                    
                    if len(name_words) < 2:
                        alerts.append(_("Species names must contain genus + species. This row is invalid and will NOT be added."))
                    else:
                        alerts.append("")
                        if name.lower() in synonyms:
                            name = synonyms[name.lower()]
                            synonym = True
                            exists = True
                        else:
                            exists = Species.objects.filter(name=name).exists()
                    
                    if synonym:
                        results.append("✓ SYN")
                    else:
                        results.append("✓" if exists else "✖️")
                    species_count += 1
                    if not exists:
                        new_species.append(name)

                df.insert(1, "Exists", results)
                df.insert(2, "Details", alerts)
                df = df.fillna("")
                html_table = df.to_html(classes="table", escape=False)

        except Exception as e:
            # 3. Catch unexpected system or database errors
            error = _("An unexpected error occurred while processing the file.")
            error += "<br><br>" + _("Technical details: ") + f"<strong>{type(e).__name__}: {str(e)}</strong>"
            messages.error(request, error)

    context = {
        "controlpanel": True,
        "menu": "documents",
        "info": info,
        "file": file,
        "df": mark_safe(html_table) if not error else None,
        "vegetation_types": VegetationType.objects.filter(site=site),
        "existing_features": existing_features,
        "nonexisting_features": nonexisting_features,
        "new_species": new_species,
        "species_count": species_count,
    }
    return render(request, "controlpanel/document.species.html", context)

@staff_member_required
def controlpanel_synonyms(request):

    site = get_site(request)
    synonyms = SpeciesSynonym.objects.all()
    
    if request.method == "POST":
        if "delete" in request.POST:
            info = SpeciesSynonym.objects.get(pk=request.POST["delete"])
            info.delete()
            messages.success(request, _("Information was deleted."))
        elif "species" in request.POST and "name" in request.POST:
            SpeciesSynonym.objects.create(species_id=request.POST["species"], name=request.POST["name"].lower())
            messages.success(request, _("Information was saved."))
        return redirect(request.get_full_path())

    context = {
        "controlpanel": True,
        "menu": "config",
        "page": "synonyms",
        "synonyms": synonyms,
        "load_select2": True,
    }
    return render(request, "controlpanel/synonyms.html", context)

@staff_member_required
def controlpanel_cleanup(request):

    site = get_site(request)
    species = Species.objects.filter(site=site).exclude(species_links__vegetation_type__site=site)

    if "remove_orphan_species" in request.POST:
        for each in species:
            each.site.remove(site)
        messages.success(request, "Orphan species were removed")
        return redirect(request.get_full_path())

    # We try to figure out which features exist but are not backed up by a reference
    SpeciesFeatureThrough = Species.features.through

    unbacked_features = SpeciesFeatureThrough.objects.exclude(
        species__log__features=F("speciesfeatures")
    ).select_related("species", "speciesfeatures")

    unbacked_features = SpeciesFeatureThrough.objects.filter(
        species__site=site
    ).exclude(
        species__log__features=F("speciesfeatures")
    ).select_related("species", "speciesfeatures").order_by("species")

    if "remove_unbacked_features" in request.POST:
        unbacked_features.delete()
        messages.success(request, "Unbacked features were removed")
        return redirect(request.get_full_path())

    context = {
        "controlpanel": True,
        "menu": "config",
        "page": "cleanup",
        "load_select2": True,
        "species": species,
        "unbacked_features": unbacked_features,
        "load_datatables": True,
    }
    return render(request, "controlpanel/cleanup.html", context)

@csrf_exempt
@staff_member_required
def controlpanel_ajax_page(request, id):
    site = get_site(request)
    info = Page.objects.get(pk=id, site=site)
    info.content = request.POST["content"]
    info.content_html = request.POST["content"]
    info.save()

    return JsonResponse({"success": True, "content": info.content_html})

@staff_member_required
def controlpanel_ajax_get_inat_data(request, id):
    info = Species.objects.get(pk=id)
    inat_info = info.get_taxa_info()
    success = False
    error = None
    if inat_info:
        success = True
        time.sleep(1) # Making sure we don't trigger the max number of requests of the API
        inat_names = info.get_common_names()
    
    if not inat_info or not inat_names:
        info = Species.objects.get(pk=id)
        error = info.meta_data["inat_error"]

    return JsonResponse({"success": success, "error": error})

@staff_member_required
def controlpanel_ajax_get_wikipedia(request, id):
    info = Species.objects.get(pk=id)
    success = False
    error = None
    description = None
    summary = None
    description = None
    language = Language.objects.get(name="English")

    try:
        url = info.meta_data["inat"]["wikipedia_url"]
        if url:
            title = url.split("/")[-1] #Get the page title from the URL
            wiki_wiki = wikipediaapi.Wikipedia("BiodiverCity Collective Platform (info@biodivercitycollective.org)", "en")
            page = wiki_wiki.page(title)

            if page.exists():
                species_text, created = SpeciesText.objects.get_or_create(
                    species=info,
                    language=language
                )
                if page.summary:
                    species_text.summary_wikipedia = page.summary
                success = True
                species_text.description_wikipedia = page.text
                species_text.save()
                description = page.text
                summary = page.summary
                if not info.meta_data:
                    info.meta_data = {}
                info.meta_data["wikipedia"] = timezone.now().date().isoformat()
                info.save()
            else:
                error = "Page does not exist"
            time.sleep(1) # Making sure we don't trigger the max number of requests of the API
        else:
            error = _("No wikipedia page found in the species profile")
    except Exception as e:
        error = str(e)

    return JsonResponse({"success": success, "error": error, "description": description, "summary": summary})

@staff_member_required
def controlpanel_shapefiles(request):

    site = get_site(request)
    files = Document.objects.filter(is_shapefile=True, site=site)

    context = {
        "controlpanel": True,
        "menu": "documents",
        "type": "shapefiles",
        "shapefiles": files,
        "title": _("Shapefiles"),
    }

    return render(request, "controlpanel/shapefiles.html", context)

@staff_member_required
def controlpanel_shapefile(request, id):
    site = get_site(request)
    info = Document.objects.filter(Q(site=site) | Q(site__isnull=True)).get(pk=id, is_shapefile=True)

    if "create_shapefile_plot" in request.POST:
        plot = info.create_shapefile_plot()
        if plot:
            messages.success(request, "Plot image was created.")
        else:
            messages.error(request, "There was a problem creating the plot.")
        return redirect(request.get_full_path())
    elif "clip" in request.POST:
        clip_boundaries = ReferenceSpace.objects.get(pk=request.POST["clip"])
        info.meta_data["clip"] = request.POST["clip"]
        info.save()

        # First we delete the spaces that are outside the clipped area
        spaces = info.spaces.exclude(Q(geometry__within=clip_boundaries.geometry)|Q(geometry__intersects=clip_boundaries.geometry))
        total_to_delete = int(spaces.count())
        spaces.delete()

        # And then we cut off those that cross boundaries
        intersecting = info.spaces.filter(geometry__intersects=clip_boundaries.geometry)
        for each in intersecting:
            sliced_geometry = each.geometry.intersection(clip_boundaries.geometry)
            each.geometry = sliced_geometry
            each.save()

        messages.success(request, f"Borders were clipped to {clip_boundaries.name}; {total_to_delete} spaces were removed and {intersecting.count()} spaces were clipped.")
        return redirect(request.get_full_path())
    elif "convert_shapefile" in request.POST:
        if info.shpinfo["count"] > 1000:
            # There is a way to limit processing items with 1000 records. However, for now if people
            # see the alert and accept it, we automatically override this limit. Later we can restrict
            # who can automatically do that and who can't
            messages.danger(request, "Too many items to process. Limit to 1000 items please.")
            info.meta_data["skip_size_check"] = True
            info.save()
        return redirect(reverse("controlpanel_shapefile_classify", args=[info.id]))
    elif "load_shapefile_info" in request.POST:
        info.load_shapefile_info()
        messages.success(request, "Shapefile info was loaded.")
        return redirect(request.get_full_path())

    size_in_bytes = 0
    # If we have spaces, let's see what the size of them is...
    if info.spaces.count():
        serialized_data = serializers.serialize("json", info.spaces.all())
        size_in_bytes = sys.getsizeof(serialized_data)

    clip_boundaries = None
    if info.meta_data and info.meta_data.get("clip"):
        try:
            clip_boundaries = ReferenceSpace.objects.get(pk=info.meta_data["clip"])
        except Exception as e:
            messages.warning(request, "We could not clip the shapefile - error: " + str(e))

    context = {
        "controlpanel": True,
        "menu": "documents",
        "type": "shapefiles",
        "info": info,
        "size_in_bytes": size_in_bytes,
        "corridors": ReferenceSpace.objects.filter(source__doc_type="CORRIDOR"),
        "clip_boundaries": clip_boundaries,
        "load_form": True,
    }
    return render(request, "controlpanel/shapefile.html", context)

@staff_member_required
def controlpanel_shapefile_form(request, id=None):
    site = get_site(request)
    info = Document()
    action = Log.LogAction.CREATE

    if id:
        info = Document.objects.filter(Q(site=site) | Q(site__isnull=True)).get(pk=id, is_shapefile=True)
        action = Log.LogAction.UPDATE

    if request.method == "POST":
        info.name = request.POST["name"]
        info.author = request.POST["author"]
        info.url = request.POST.get("url")
        info.color = request.POST.get("color")
        info.doc_type = request.POST["doc_type"]
        info.description = request.POST.get("description")
        info.include_in_site_analysis = True if request.POST.get("include_in_site_analysis") else False
        info.is_active = True if request.POST.get("is_active") == "1" else False
        info.site = site
        if not info.meta_data:
            info.meta_data = {}
        else:
            # Remove any settings that might exist
            info.meta_data.pop("single_reference_space", None)
            info.meta_data.pop("group_spaces_by_name", None)

        info.save()
        log_action(request, action, f"Shapefile: {info.name}")

        uploaded_files = request.FILES.getlist("file")

        if uploaded_files:
            info.attachments.all().delete()

            for uploaded_file in uploaded_files:
                # If it's a zip, we extract all files and save them separately...
                if uploaded_file.name.endswith(".zip"):
                    with zipfile.ZipFile(uploaded_file, "r") as zip_ref:
                        
                        # Extract all the contents into a temporary directory
                        my_uuid = uuid.uuid4()
                        temp_dir = "/tmp/" + f"{info.id}-{my_uuid}/"
                        os.makedirs(temp_dir, exist_ok=True)
                        #zip_ref.extractall(temp_dir)

                        for file in zip_ref.namelist():
                            extracted_filename = os.path.basename(file)
                            zip_ref.extract(file, temp_dir)

                            # We move all files into the main directory
                            if file != extracted_filename:
                                os.rename(os.path.join(temp_dir, file), os.path.join(temp_dir, extracted_filename))

                        # Loop through all extracted files
                        for filename in os.listdir(temp_dir):
                            file_path = os.path.join(temp_dir, filename)
                            if os.path.isfile(file_path):
                                with open(file_path, "rb") as f:
                                    attachment = Attachment()
                                    attachment.attached_to = info
                                    attachment.file.save(filename, File(f), save=True)

                    for filename in os.listdir(temp_dir):
                        file_path = os.path.join(temp_dir, filename)
                        
                        # Check if it's a file and remove it
                        if os.path.isfile(file_path):
                            os.remove(file_path)
                        # If it's a directory, recursively remove it
                        elif os.path.isdir(file_path):
                            shutil.rmtree(file_path)

                    os.rmdir(temp_dir)

                else:
                    Attachment.objects.create(file=uploaded_file, attached_to=info)

        messages.success(request, "Information was saved.")
        return redirect(reverse("controlpanel_shapefiles"))

    context = {
        "controlpanel": True,
        "menu": "documents",
        "type": "shapefiles",
        "info": info,
        "load_form": True,
        "doc_types": Document.DOC_TYPES,
    }
    return render(request, "controlpanel/shapefile.form.html", context)

@staff_member_required
def controlpanel_shapefile_dataviz(request, id):
    site = get_site(request)
    shapefile = Document.objects.filter(Q(site=site) | Q(site__isnull=True)).get(pk=id, is_shapefile=True)

    info = Dataviz.objects.get_or_create(site=site, shapefile=shapefile)
    info = info[0]
    
    if request.method == "POST":
        info.colors = {
            "option": request.POST.get("colors"),
            "color": request.POST.get("color"),
        }
        if "color_set_feature" in request.POST:
            info.colors["set_feature"] = request.POST["color_set_feature"]
        if "color_features" in request.POST:
            try:
                info.colors["features"] = json.loads(request.POST["color_features"])
            except json.JSONDecodeError:
                messages.warning(request, "JSON object is not valid and was not saved")
        info.mapstyle_id = request.POST.get("mapstyle")
        info.opacity = request.POST.get("opacity")
        info.fill_opacity = request.POST.get("fill_opacity")
        info.line_width = request.POST.get("line_width")

        info.save()

        messages.success(request, "Information was saved.")
        return redirect(request.get_full_path())

    context = {
        "controlpanel": True,
        "menu": "documents",
        "type": "shapefiles",
        "info": info,
        "load_form": True,
        "styles": MapStyle.objects.all(),
    }
    return render(request, "controlpanel/shapefile.dataviz.html", context)

@staff_member_required
def controlpanel_shapefile_classify(request, id):
    site = get_site(request)
    info = Document.objects.filter(Q(site=site) | Q(site__isnull=True)).get(pk=id, is_shapefile=True)
    layer = info.get_gis_layer()

    if request.method == "POST":
        import_columns = []
        if not "columns" in info.meta_data:
            info.meta_data["columns"] = {}

        for field in layer[0].fields:
            setting = request.POST.get(f"action[{field}]")

            if setting == "primary":
                info.meta_data["columns"]["name"] = field
            elif setting == "import":
                import_columns.append(field)

            info.meta_data["columns"]["import"] = import_columns
        info.meta_data["clip"] = request.POST.get("clip")

        info.meta_data.pop("single_reference_space", None)
        info.meta_data.pop("group_spaces_by_name", None)

        if request.POST["processing"] == "single_reference_space":
            info.meta_data["single_reference_space"] = True
        elif request.POST["processing"] == "group_spaces_by_name":
            info.meta_data["group_spaces_by_name"] = True

        info.save()

        info.spaces.all().delete()
        info.convert_shapefile()
        messages.success(request, "Shapefile data was imported into the system")
        return redirect(reverse("controlpanel_shapefile", args=[info.id]))

    context = {
        "controlpanel": True,
        "menu": "documents",
        "type": "shapefiles",
        "info": info,
        "layer": layer,
    }
    return render(request, "controlpanel/shapefile.classify.html", context)

@staff_member_required
def controlpanel_species_overview(request):

    site = get_site(request)
    species = Species.objects.filter(site=site)
    veg_total = species.filter(Q(vegetation_types__in=site.vegetation_types.all())|Q(vegetation_types__isnull=True)) \
        .values("vegetation_types__name", "vegetation_types__id").annotate(count=Count("id"))
    source_docs = SpeciesVegetationTypeLink.objects.filter(file__attached_to__site=site) \
        .values("file__attached_to__name", "file__attached_to__id").annotate(count=Count("id"))
    features = SpeciesFeatures.objects.filter(site=site).order_by("species_type", "name").annotate(
        total=Count("species", filter=Q(species__site=site))
    )
    orphans = species.exclude(species_links__vegetation_type__in=site.vegetation_types.all()).count()

    context = {
        "controlpanel": True,
        "menu": "species",
        "all": Species.objects.all().count(),
        "site": species.count(),
        "inat": species.filter(meta_data__has_key="inat").count(),
        "non_inat": species.exclude(meta_data__has_key="inat").count(),
        "veg_total": veg_total,
        "source_docs": source_docs,
        "features": features,
        "orphans": orphans,
        "load_select2": True,
    }
    return render(request, "controlpanel/species.overview.html", context)


@staff_member_required
def controlpanel_species_list(request):

    site = get_site(request)
    species = Species.objects.filter(site=site)
    filter_text = []
    source = None

    if "file" in request.GET:
        species = Species.objects.filter(log__file_id=request.GET["file"])
        file = Attachment.objects.get(pk=request.GET["file"])
        filter_text.append(_("File") + ": " + str(file.attached_to))
        source = file.attached_to
    elif "site" in request.GET:
        site = Site.objects.get(pk=request.GET["site"])
        species = species.filter(site=site)
    elif "vegetation" in request.GET:
        if request.GET["vegetation"] == "None":
            species = species.filter(vegetation_types__isnull=True)
            filter_text.append(_("Vegetation type") + ": " + _("not set"))
        else:
            vegetation_type = VegetationType.objects.get(pk=request.GET["vegetation"])
            filter_text.append(_("Vegetation type") + ": " + vegetation_type.name)
            species = species.filter(vegetation_types=vegetation_type)
    elif "feature" in request.GET:
        feature = SpeciesFeatures.objects.get(pk=request.GET["feature"])
        species = species.filter(features=feature)
        filter_text.append(_("Feature") + ": " + feature.name)
    elif "inat" in request.GET:
        species = species.filter(meta_data__has_key="inat")
        filter_text.append(_("iNaturalist information available"))
    elif "no_inat" in request.GET:
        species = species.filter(~Q(meta_data__has_key="inat"))
        filter_text.append(_("iNaturalist information unavailable"))
    elif "orphans" in request.GET:
        species = species.exclude(species_links__vegetation_type__in=site.vegetation_types.all())
        filter_text.append(_("Orphaned species"))
    elif "name" in request.GET:
        name = request.GET["name"].strip()
        species = Species.objects.filter(name__icontains=name)

    if "check_names" in request.GET:
        include_ids = []
        for each in species:
            try:
                inat = each.meta_data["inat"]
                name_inat = inat.get("preferred_common_name")
                name_inat = name_inat.lower() if name_inat else name_inat
                name_en = each.name_en
                name_en = name_en.lower() if name_en else name_en
                if name_inat != name_en:
                    old = name_en
                    old = str(old)
                    include_ids.append(each.id)
                    if request.method == "POST":
                        english = each.texts.get(language_id=1)
                        english.common_name = name_inat
                        english.save()
                        messages.success(request, f"Species was changed from {old} to {name_inat}")
            except Exception as e:
                messages.warning(request, f"Could not find inat info for: {each.name}")
        if request.method == "POST":
            return redirect(reverse("controlpanel_species_list"))
        species = species.filter(pk__in=include_ids)
        if not species:
            messages.success(request, _("All names are in sync with iNaturalist"))

    if "capitalize_names" in request.GET:
        include_ids = []
        for each in species:
            if each.name_en:
                name_en = each.name_en
                if name_en != string.capwords(name_en):
                    include_ids.append(each.id)
                    if request.method == "POST":
                        old = name_en
                        old = str(old)
                        english = each.texts.get(language_id=1)
                        english.common_name = string.capwords(name_en)
                        english.save()
                        messages.success(request, f"Name was changed from {old} to {english.common_name}")
        species = species.filter(pk__in=include_ids)

    context = {
        "controlpanel": True,
        "menu": "species",
        "species": species,
        "title": _("Species list"),
        "load_datatables": True,
        "filter_text": filter_text,
        "source": source,
    }

    if "import" in request.GET:
        context["inat_missing"] = species.filter(~Q(meta_data__has_key="inat")).count()

    if "descriptions" in request.GET:

        description_subquery = SpeciesText.objects.filter(
            species=OuterRef("pk"),
            language=Language.objects.get(name="English")
        ).values("description_wikipedia")[:1]  # Get the first matching description

        description_subquery_en = SpeciesText.objects.filter(
            species=OuterRef("pk"),
            language=Language.objects.get(name="English")
        ).values("description")[:1]  # Get the first matching description

        context["languages"] = Language.objects.all()
        context["species"] = species.annotate(
            description_wikipedia = Subquery(description_subquery, output_field=CharField()),
            description = Subquery(description_subquery_en, output_field=CharField())
        )
        return render(request, "controlpanel/species.descriptions.html", context)
    else:
        return render(request, "controlpanel/species.list.html", context)

# Used while we migrate from the old system
# Can be removed after completing migrations
def temp_html_fix_text(s):
    import html
    import re
    if not s:
        return s
    s = html.unescape(s)

    # Step 2: Remove <br /> tags using regex
    s = re.sub(r'<br\s*/?>', '', s)
    return s

@staff_member_required
def controlpanel_species(request, id=None):

    if id:
        info = Species.objects.get(pk=id)
    else:
        info = Species()

    languages = Language.objects.all()
    redirect_url = request.GET.get("next") if "next" in request.GET else reverse("controlpanel_species_list")

    if "activate" in request.GET:
        info.site.add(get_site(request))
        messages.success(request, _("Species was activated."))
        return redirect(request.path)

    if request.method == "POST":

        if "delete" in request.POST:
            info.delete()
            messages.success(request, _("Species was removed from the database."))
            return redirect(redirect_url)

        if "deactivate" in request.POST:
            info.site.remove(get_site(request))
            messages.success(request, _("Species was deactivated."))
            return redirect(redirect_url)

        if id:
            info.features.clear()
            info.vegetation_types.clear()

        info.name = request.POST["name"].strip()
        info.genus_id = request.POST.get("genus")
        info.family_id = request.POST.get("family")
        links = [link.strip() for link in request.POST.getlist("links") if link.strip()]
        info.links = links if links else None

        if not info.genus_id and request.POST.get("new_genus"):
            info.genus = Genus.objects.create(name=request.POST.get("new_genus"))
        elif not info.genus_id:
            name = info.name
            info.genus = Genus.objects.create(name=name.split()[0])

        if not info.family_id and request.POST.get("new_family"):
            info.family = Family.objects.create(name=request.POST.get("new_family"))

        info.save()

        if not id:
            info.get_taxa_info()
            messages.success(request, "Species was added and data retrieved from iNat. Add more info below.")
            return redirect(reverse("controlpanel_species", args=[info.id]))

        else:

            info.features.add(*SpeciesFeatures.objects.filter(id__in=request.POST.getlist("features")))
            info.vegetation_types.add(*VegetationType.objects.filter(id__in=request.POST.getlist("vegetation_types")))

            for language in languages:
                common_name = request.POST.get(f"common_name_{language.id}")
                description = request.POST.get(f"description_{language.id}")
                seed = request.POST.get(f"propagation_seed_{language.id}")
                cutting = request.POST.get(f"propagation_cutting_{language.id}")

                species_text, created = SpeciesText.objects.get_or_create(
                    species=info,
                    language=language
                )

                if common_name or description or seed or cutting:
                    species_text.common_name = common_name
                    species_text.description = description
                    species_text.propagation_seed = seed
                    species_text.propagation_cutting = cutting
                    species_text.save()
                else:
                    species_text.delete()

        messages.success(request, "Information was saved.")

        return redirect(redirect_url)

    # Put all the text inside a dictionary so we can retrieve it and fill inputs/textareas
    texts = {}
    if info.id:
        for each in info.texts.all():
            texts[each.language.id] = { 
                "description": each.description, 
                "description_wikipedia": each.description_wikipedia,
                "name": each.common_name, 
                "seed": each.propagation_seed, 
                "cutting": each.propagation_cutting,
                "alternatives": each.alternative_names,
            }

    inat_names = None
    inat_active_names = None
    try:
        inat = json.dumps(info.meta_data["inat"], indent=2)
        if "inat_names" in info.meta_data:
            inat_names = json.dumps(info.meta_data["inat_names"], indent=2)
        if "inat_active_names" in info.meta_data:
            inat_active_names = json.dumps(info.meta_data["inat_active_names"], indent=2)
    except:
        inat = None

    context = {
        "controlpanel": True,
        "menu": "species",
        "genus_list": Genus.objects.all(),
        "family_list": Family.objects.all(),
        "features_list": SpeciesFeatures.objects.all().prefetch_related("site"),
        "vegetation_types_list": VegetationType.objects.all(),
        "info": info,
        "languages": languages,
        "texts": texts,
        "title": info.name if info.name else "Add new species",
        "inat": inat,
        "inat_names": inat_names,
        "inat_active_names": inat_active_names,
    }

    return render(request, "controlpanel/species.html", context)

@staff_member_required
def controlpanel_photos(request):

    site = get_site(request)
    photos = None

    if "id" in request.GET:
        table = request.GET["table"]
        if table == "garden":
            photos = Photo.objects.filter(garden_id=request.GET["id"])
        if table == "species":
            photos = Photo.objects.filter(species_id=request.GET["id"])
        if table == "page":
            info = Page.objects.get(id=request.GET["id"], site=site)
            photos = info.photos.all()

    species = None
    if request.GET.get("table") == "species" and "id" in request.GET:
        species = Species.objects.get(pk=request.GET["id"])
    elif "species_search" in request.GET:
        query = request.GET["species_search"]
        species = Species.objects.filter(
            Q(name__icontains=query) | 
            Q(texts__common_name__icontains=query, texts__language_id=LANGUAGE_ID)
        )
        photos = Photo.objects.filter(species__in=species)

    context = {
        "controlpanel": True,
        "menu": "photos",
        "gardens": Garden.objects.filter(site=site),
        "pages": Page.objects.filter(site=site),
        "photos": photos,
        "load_select2": True,
        "species": species,
    }
    return render(request, "controlpanel/photos.html", context)

@staff_member_required
def controlpanel_photo(request, id):

    site = get_site(request)
    info = Photo.objects.get(pk=id)

    context = {
        "controlpanel": True,
        "menu": "photos",
        "info": info,
    }
    return render(request, "controlpanel/photo.html", context)

@staff_member_required
def controlpanel_vegetation_types(request):

    site = get_site(request)
    vegetation_types = VegetationType.objects.filter(site=site)

    context = {
        "controlpanel": True,
        "menu": "vegetation_types",
        "vegetation_types": vegetation_types
    }
    return render(request, "controlpanel/vegetation_types.html", context)

@staff_member_required
def controlpanel_vegetation_type(request, id):

    site = get_site(request)
    info = VegetationType.objects.get(site=site, pk=id)

    context = {
        "controlpanel": True,
        "menu": "vegetation_types",
        "info": info,
    }
    return render(request, "controlpanel/vegetation_type.html", context)

@staff_member_required
def controlpanel_vegetation_type_form(request, id=None):

    site = get_site(request)
    info = VegetationType.objects.get(site=site, pk=id) if id else None

    if request.method == "POST":
        if not info:
            info = VegetationType()
            info.site = site
            info.slug = slugify(request.POST["name"])

        info.name = request.POST["name"]

        # Auto-insert by editor
        description = request.POST["description"]
        string_to_remove = [
            ' rel="noopener noreferrer" target="_blank"',
            '<p><br></p>',
            '<ol><li data-list="bullet"><span class="ql-ui" contenteditable="false"></span><br></li></ol>',
        ]
        for each in string_to_remove:
            description = description.replace(each, "")
        info.description = description
        info.redlist_id = request.POST.get("redlist", None)
        info.is_negative = True if request.POST.get("is_negative") == "1" else False
        info.save()
        messages.success(request, _("The information has been saved."))
        if "redirect" in request.GET:
            return redirect(request.GET["redirect"])
        else:
            return redirect(reverse("controlpanel_vegetation_types"))

    context = {
        "controlpanel": True,
        "menu": "vegetation_types",
        "info": info,
        "quill": True,
        "redlist": Redlist.objects.all(),
    }
    return render(request, "controlpanel/vegetation_type.form.html", context)

@staff_member_required
def controlpanel_highlight(request):

    site = get_site(request)
    info = None
    if "load" in request.GET:
        info = Species.objects.get(pk=request.GET["load"])

    if request.method == "POST":
        highlight = {
            "name": request.POST["name"],
            "description": request.POST["description"],
            "image": request.POST["image"],
            "url": request.POST["url"],
            "date": timezone.now().strftime("%b %d, %Y"),
        }
        site.meta_data["highlight_en"] = highlight
        site.save()
        messages.success(request, _("The new monthly highlight has been saved."))
        return redirect(request.path)

    context = {
        "controlpanel": True,
        "menu": "content",
        "title": _("Monthly highlight"),
        "info": info,
        "page": "highlight",
    }
    return render(request, "controlpanel/highlight.html", context)

@staff_member_required
def controlpanel_features(request):

    site = get_site(request)

    if request.method == "POST":
        selected_ids = [int(f_id) for f_id in request.POST.getlist("feature")]

        # Delete any features that were unchecked
        FeatureSiteScore.objects.filter(site=site).exclude(feature_id__in=selected_ids).delete()

        # Find which selected IDs don't exist yet for this site
        existing_ids = FeatureSiteScore.objects.filter(site=site).values_list("feature_id", flat=True)
        missing_ids = set(selected_ids) - set(existing_ids)
        new_features = [
            FeatureSiteScore(site=site, feature_id=f_id) 
            for f_id in missing_ids
        ]
        FeatureSiteScore.objects.bulk_create(new_features)

        messages.success(request, _("Feature configuration has been saved."))
        return redirect(request.path)

    context = {
        "controlpanel": True,
        "page": "features",
        "title": _("Features"),
        "features": SpeciesFeatures.objects.all().prefetch_related("site"),
    }
    return render(request, "controlpanel/features.html", context)

@staff_member_required
def controlpanel_scoring(request):

    site = get_site(request)

    diversity = SpeciesFeatures.objects.filter(
        species_type__in=[SpeciesFeatures.SpeciesType.SUCCESSION,SpeciesFeatures.SpeciesType.TYPE], site=site
    )

    criteria = {}
    for each in DiversityCriteria.objects.filter(vegetation_type__site=site):
        if not each.vegetation_type_id in criteria:
            criteria[each.vegetation_type_id] = {}
        criteria[each.vegetation_type_id][each.feature_id] = each.quantity

    context = {
        "controlpanel": True,
        "menu": "planner",
        "page": "scoring",
        "title": _("Scoring"),
        "vegetation": VegetationType.objects.filter(site=site, is_negative=False),
        "invasives": VegetationType.objects.filter(site=site, is_negative=True),
        "features": Page.objects.filter(site=site, page_type=Page.PageType.TARGET),
        "diversity": diversity,
        "criteria": criteria,
        "feature_scores": FeatureSiteScore.objects.filter(site=site).order_by("feature__species_type", "feature__name"),
    }
    if request.method == "POST":
        for each in context["features"]:
            min_species = request.POST.get(f"minimum_species_{each.id}")
            min_flowering = request.POST.get(f"minimum_flowering_{each.id}")
            if min_species:
                each.meta_data["score_minimum_species"] = min_species
            elif "score_minimum_species" in each.meta_data:
                del each.meta_data["score_minimum_species"]
            if min_flowering:
                each.meta_data["score_minimum_flowering"] = min_flowering
            elif "score_minimum_flowering" in each.meta_data:
                del each.meta_data["score_minimum_flowering"]
            each.save()

        for each in context["vegetation"]:
            each.criteria.all().delete()
            for feature in diversity:
                quantity = int(request.POST.get(f"feature_{each.id}_{feature.id}", 0) or 0)
                if int(quantity) > 0:
                    DiversityCriteria.objects.create(vegetation_type=each, feature=feature, quantity=quantity)
            min_species = request.POST.get(f"minimum_species_{each.id}") or None
            each.minimum_species = min_species
            each.save()

        for each in context["invasives"]:
            negative_points = request.POST.get(f"negative_points_{each.id}") or None
            each.negative_points = negative_points
            each.save()

        for each in context["feature_scores"]:
            each.points = request.POST.get(f"feature_points_{each.id}")
            each.save()

        messages.success(request, _("The new monthly highlight has been saved."))
        return redirect(request.path)

    return render(request, "controlpanel/scoring.html", context)

@staff_member_required
def controlpanel_calendar(request):

    site = get_site(request)

    activity = None
    if request.GET.get("edit"):
        activity = GardeningActivity.objects.get(site=site, id=request.GET["edit"])

    if request.method == "POST":
        if not activity:
            activity = GardeningActivity()
        activity.site = site
        activity.name = request.POST["activity"]
        activity.position = request.POST["position"]
        activity.save()
        return redirect(request.path)

    activities = GardeningActivity.objects.filter(site=site)

    context = {
        "controlpanel": True,
        "menu": "planner",
        "page": "calendar",
        "title": _("Activities calendar"),
        "activities": activities,
        "activity": activity,
    }

    return render(request, "controlpanel/calendar.html", context)


@staff_member_required
def controlpanel_activity(request, id):

    site = get_site(request)
    activity = GardeningActivity.objects.get(site=site, id=id)

    calendar_by_month = {
        c.month: c for c in activity.calendar.all()
    }

    if request.method == "POST":
        for month, month_label in MONTH_CHOICES:
            details = request.POST.get(f"details_{month}", "").strip()
            intensity = request.POST.get(f"intensity_{month}")

            ActivityCalendar.objects.update_or_create(
                activity=activity,
                month=month,
                defaults={
                    "details": details or None,
                    "intensity": intensity,
                },
            )
        messages.success(request, _("Information was saved."))
        return redirect("controlpanel_calendar")

    context = {
        "controlpanel": True,
        "menu": "planner",
        "page": "calendar",
        "title": activity,
        "activity": activity,
        "months": MONTH_CHOICES,
        "intensity_choices": ActivityCalendar.Intensity.choices,
        "calendar_by_month": calendar_by_month,
    }

    return render(request, "controlpanel/calendar.activity.html", context)

@staff_member_required
def controlpanel_units(request):
    site = get_site(request)

    if "delete" in request.GET:
        unit = InventoryUnit.objects.get(pk=request.GET["delete"], site=site)
        if NurseryInventory.objects.filter(unit=unit).exists():
            messages.error(request, _("There is inventory with this unit - change that first before we can delete this unit."))
        else:
            unit.delete()
            messages.success(request, _("Unit was removed"))
        return redirect(request.path)

    context = {
        "controlpanel": True,
        "menu": "planner",
        "units": InventoryUnit.objects.filter(site=site),
        "page_type": 6, # To mark the correct menu item in the nav
    }
    return render(request, "controlpanel/units.html", context)

@staff_member_required
def controlpanel_unit(request, id=None):

    site = get_site(request)
    info = InventoryUnit()
    if id:
        info = InventoryUnit.objects.get(pk=id, site=site)

    if request.method == "POST":
        info.unit = request.POST["name"]
        info.site = site
        info.save()

        messages.success(request, _("Information was saved."))
        return redirect(reverse("controlpanel_units"))

    context = {
        "controlpanel": True,
        "menu": "planner",
        "info": info,
        "page_type": 6, # To mark the correct menu item in the nav
    }
    return render(request, "controlpanel/unit.html", context)

@staff_member_required
def controlpanel_users(request):
    site = get_site(request)

    context = {
        "controlpanel": True,
        "menu": "users",
        "users": User.objects.filter(gardens__site=site),
    }
    return render(request, "controlpanel/users.html", context)

@staff_member_required
def controlpanel_user(request, id=None):

    site = get_site(request)
    info = User()
    if id:
        info = User.objects.get(pk=id)

    if request.method == "POST":
        info.first_name = request.POST["first_name"]
        info.email = request.POST["email"]
        info.username = request.POST["email"]
        info.is_active = True if request.POST.get("is_active") else False
        info.is_superuser = True if request.POST.get("is_superuser") else False
        info.is_staff = True if request.POST.get("is_staff") else False
        if "password_change" in request.POST and request.POST["password_change"]:
            info.set_password(request.POST["password_change"])
        info.save()

        messages.success(request, _("Information was saved."))
        return redirect(reverse("controlpanel_users"))

    context = {
        "controlpanel": True,
        "menu": "users",
        "info": info,
    }
    return render(request, "controlpanel/user.html", context)

@staff_member_required
def controlpanel_corridor(request):

    site = get_site(request)
    corridor = ReferenceSpace.objects.filter(source=site.corridor)
    if corridor:
        corridor = corridor[0]

    if request.method == "POST":
        polygon_data = request.POST.get("polygon_data")

        if polygon_data:
            geojson_list = json.loads(polygon_data)

            polygons = []
            for feature in geojson_list:
                geom = geos.GEOSGeometry(json.dumps(feature["geometry"]))
                polygons.append(geom)

            # If multiple polygons, use MultiPolygon
            if len(polygons) == 1:
                corridor.geometry = polygons[0]
            else:
                corridor.geometry = geos.MultiPolygon(polygons)
            corridor.save()
            messages.success(request, _("Information was saved."))

    # Simplify because there are often too many edges
    corridor.geometry = corridor.geometry.simplify(tolerance=0.00002, preserve_topology=True)

    context = {
        "controlpanel": True,
        "menu": "config",
        "page": "corridor",
        "site": site,
        "garden": corridor,
        "map_draw_polygon": True,
        "load_map": True,
    }
    return render(request, "controlpanel/corridor.html", context)

# AJAX
def ajax_species(request):
    query = request.GET.get("q")
    site = get_site(request)

    common_name_subquery = SpeciesText.objects.filter(
        species=OuterRef("pk"),
        language_id=LANGUAGE_ID
    ).values("common_name")[:1]

    species = Species.objects.prefetch_related("site").filter(
        Q(name__icontains=query) | 
        Q(texts__common_name__icontains=query, texts__language_id=LANGUAGE_ID)
    ).annotate(common_name=Subquery(common_name_subquery)).distinct()

    if "active_only" in request.GET:
        species = species.filter(site=site)

    results = []
    for each in species:

        if "active_only" in request.GET:
            is_active = True
        else:
            is_active = site in each.site.all()

        results.append({
            "id": each.id,
            "name": each.name,
            "common_name": each.common_name,
            "active": is_active,
        })

    return JsonResponse(results, safe=False)
