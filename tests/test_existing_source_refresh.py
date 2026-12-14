import importlib.util,json
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('existing_sources',Path(__file__).resolve().parents[1]/'scripts/refresh-existing-source-listings.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

class ExistingSourceTests(unittest.TestCase):
    checked='2026-12-14T02:00:00+00:00'

    def bmsoat(self):
        url='https://bmsoat.com/product/bmw-3-series/'
        body=f'''<link rel="canonical" href="{url}"><h1 class="product_title">BMW 3 Series</h1><form class="cart"></form>
        <div class="summary"><p class="price">$ 8,650,000.00</p></div>
        <table class="woocommerce-product-attributes"><tr><th>Location</th><td>Success</td></tr>
        <tr><th>Year</th><td>2019</td></tr><tr><th>Transmission</th><td>Automatic</td></tr></table>
        <div class="elementor-icon-box-content"><h3 class="elementor-icon-box-title">Georgetown</h3><p>Tel: 231-8451/643-5955</p></div>
        <div class="elementor-icon-box-content"><h3 class="elementor-icon-box-title">Success</h3><p>Success Public Road, Tel: 604-0009</p></div>
        <div class="woocommerce-product-gallery"><img data-large_image="/own-car.jpg"></div>'''
        return url,body

    def test_branch_contact_and_year_bind_to_the_primary_vehicle(self):
        url,body=self.bmsoat();row=module.parse_listing('bmsoat',body,url,self.checked)
        self.assertEqual((row['title'],row['year']),('BMW 3 Series','2019'))
        self.assertEqual((row['city'],row['phone']),('Success','+5926040009'))
        self.assertEqual(row['image_urls'],'https://bmsoat.com/own-car.jpg')
        self.assertEqual(row['price_value'],'8650000.00')
        self.assertEqual((row['condition'],row['mileage_km']),('',''))
        for invalid in [body.replace('<td>Success</td>','<td>Unknown branch</td>'),body.replace('604-0009','not published'),
                        body.replace(url,'https://bmsoat.com/product/foreign/')]:
            with self.assertRaises(ValueError):module.parse_listing('bmsoat',invalid,url,self.checked)

    def test_saitech_requires_own_product_id_and_stock(self):
        url='https://saitechauto.com/product/grille-micra-3523'
        body='''<h1 class="product__title">GRILLE MICRA</h1><input name="product_id" value="3523">
        <span class="product__stock">In Stock</span><span class="product__price--current">AED 286.00</span>
        <p>Ras Al Khor Industrial Area 2, Dubai</p><a href="tel:+97143332295">Call</a>
        <div class="product__gallery"><img src="/grille.jpg"></div>'''
        row=module.parse_listing('saitech',body,url,self.checked)
        self.assertEqual((row['country'],row['app_subcategory'],row['price_value']),('United Arab Emirates','auto_parts','286.00'))
        for invalid in [body.replace('value="3523"','value="9999"'),body.replace('In Stock','Out Of Stock')]:
            with self.assertRaises(ValueError):module.parse_listing('saitech',invalid,url,self.checked)

    def test_unspecified_vehicle_branch_stays_unspecified_with_public_company_contact(self):
        url,body=self.bmsoat()
        body=body.replace('<tr><th>Location</th><td>Success</td></tr>','')
        row=module.parse_listing('bmsoat',body,url,self.checked)
        self.assertEqual((row['city'],row['country'],row['phone']),('','Guyana','+5926435955'))
        self.assertEqual(json.loads(row['attributes'])['contactScope'],'company_contact_vehicle_location_unspecified')

    def test_sebu_requires_same_ad_seller_public_phone_and_photos(self):
        url='https://sebu.co.ke/own-phone.html'
        ad={'id':'123','titleid':'own-phone.html','title':'Own smartphone','category':'electronics','status':'active',
            'userid':'4','seller':{'userid':'4','phone':'0712345678','name':'Own seller'},
            'images':[{'url':'https://pictures.sebu.co.ke/own.jpg','sort':1}],
            'amount':'12000','area_name':'Nairobi'}
        def document(data):
            payload=json.dumps(data).replace('\\','\\\\').replace("'","\\'")
            return f'<link rel="canonical" href="{url}"><script>const ad = JSON.parse(\'{payload}\');</script>'
        row=module.parse_listing('sebu',document(ad),url,self.checked)
        self.assertEqual((row['seller'],row['phone']),('Own seller','+254712345678'))
        self.assertEqual(row['image_urls'],'https://pictures.sebu.co.ke/own.jpg')
        for invalid in [{**ad,'titleid':'foreign.html'},{**ad,'userid':'999'},
                        {**ad,'seller':{**ad['seller'],'phone':'123'}},{**ad,'images':[]}]:
            with self.assertRaises(ValueError):module.parse_listing('sebu',document(invalid),url,self.checked)

if __name__=='__main__':unittest.main()
